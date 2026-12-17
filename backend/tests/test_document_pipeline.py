"""整合測試：上傳 → 背景處理（轉檔/OCR/切分/向量化）→ 文件狀態與問答檢索。

Celery 不真的啟動，直接呼叫背景任務的 async 主體；LLM 與 Redis 推播以假物件取代。
"""

import fitz
import pytest
from sqlalchemy import select

from app.models.database import SessionLocal
from app.models.tables import Document
from app.services.chroma_service import ChromaService
from app.services.llm_client import LLMClient
from app.tasks import document_tasks

FAKE_EMBEDDING = [0.1] * 8


@pytest.fixture
def pipeline(monkeypatch):
    pushed: list[dict] = []

    async def fake_push(user_id, message):
        pushed.append(message)

    async def fake_embed(self, texts, user_id=None):
        return [FAKE_EMBEDDING for _ in texts]

    async def fake_provider_summary(self, feature):
        return {
            "base_url": "http://fake",
            "model": "fake-vision",
            "timeout": 30,
            "fallback_count": 0,
        }

    async def fake_vision(self, image_base64, prompt, user_id=None):
        return "OCR 辨識出的投影片文字。"

    monkeypatch.setattr(document_tasks, "push_to_user", fake_push)
    monkeypatch.setattr(LLMClient, "embed", fake_embed)
    monkeypatch.setattr(LLMClient, "provider_summary", fake_provider_summary)
    monkeypatch.setattr(LLMClient, "vision", fake_vision)
    return pushed


async def _upload(client, headers, file):
    res = await client.post(
        "/legal/consent", json={"consent_type": "copyright_declaration"}, headers=headers
    )
    assert res.status_code == 200
    res = await client.post("/documents/upload", files={"file": file}, headers=headers)
    assert res.status_code == 200, res.text
    return res.json()["id"]


# TC-03 / TC-R06 / TC-R07：MD 上傳到 ready 並建索引
async def test_markdown_upload_is_processed_to_ready_and_indexed(client, register, pipeline):
    alice = await register("alice")
    doc_id = await _upload(
        client,
        alice["headers"],
        ("notes.md", "# 排序\n\n快速排序使用分治法。".encode(), "text/markdown"),
    )

    await document_tasks._process_async(doc_id, alice["id"])

    status = (await client.get(f"/documents/{doc_id}/status", headers=alice["headers"])).json()
    assert status["status"] == "ready"
    assert status["chunk_count"] >= 1
    chunks = await ChromaService().get_document_chunks(alice["id"], None, [doc_id])
    assert any("分治法" in c["text"] for c in chunks)
    assert [m["status"] for m in pipeline if m["type"] == "doc_status"] == ["embedding"]
    assert pipeline[-1] == {"type": "doc_ready", "doc_id": doc_id}


# TC-03 / TC-R06：PDF 轉圖、OCR、進度
async def test_pdf_upload_runs_convert_and_ocr_with_progress(client, register, pipeline):
    alice = await register("alice")
    pdf = fitz.open()
    for _ in range(2):
        pdf.new_page()
    doc_id = await _upload(
        client, alice["headers"], ("slides.pdf", pdf.tobytes(), "application/pdf")
    )

    await document_tasks._process_async(doc_id, alice["id"])

    status = (await client.get(f"/documents/{doc_id}/status", headers=alice["headers"])).json()
    assert status["status"] == "ready"
    assert status["page_count"] == 2
    progress = [m.get("progress") for m in pipeline if m.get("status") == "ocr_processing"]
    assert progress == [50, 100]
    content = await client.get(f"/documents/{doc_id}/content", headers=alice["headers"])
    assert content.status_code == 200
    assert "OCR 辨識出的投影片文字" in content.text


# TC-R06 / BE-RLR-001：失敗有 error 狀態與訊息
async def test_processing_error_is_recorded_on_document(client, register, pipeline):
    alice = await register("alice")
    doc_id = await _upload(client, alice["headers"], ("notes.md", b"# hi", "text/markdown"))

    await document_tasks._set_error(doc_id, alice["id"], "OCR failed: " + "x" * 3000)

    status = (await client.get(f"/documents/{doc_id}/status", headers=alice["headers"])).json()
    assert status["status"] == "error"
    assert len(status["error_msg"]) == 2000
    assert pipeline[-1]["status"] == "error"


# TC-NFR01：不處理他人文件
async def test_processing_ignores_other_users_document(client, register, pipeline):
    alice = await register("alice")
    bob = await register("bob")
    doc_id = await _upload(client, alice["headers"], ("notes.md", b"# hi", "text/markdown"))

    await document_tasks._process_async(doc_id, bob["id"])

    async with SessionLocal() as db:
        doc = (await db.execute(select(Document).where(Document.id == doc_id))).scalar_one()
    assert doc.status != "ready"
    assert pipeline == []
