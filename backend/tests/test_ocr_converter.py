"""文件轉圖片與 Vision OCR（LLM 以假物件取代）。"""

import json

import fitz
import pytest

from app.services import converter, ocr_service
from app.services.llm_client import LLMClient

PROVIDER = {"base_url": "http://fake", "model": "fake-vision", "timeout": 30, "fallback_count": 0}


@pytest.fixture
def vision(monkeypatch):
    calls: list[str] = []
    state = {"error": None}

    async def fake_provider_summary(self, feature):
        return PROVIDER

    async def fake_vision(self, image_base64, prompt, user_id=None):
        calls.append(image_base64)
        if state["error"]:
            raise state["error"]
        return f"第 {len(calls)} 次辨識"

    monkeypatch.setattr(LLMClient, "provider_summary", fake_provider_summary)
    monkeypatch.setattr(LLMClient, "vision", fake_vision)
    return {"calls": calls, "state": state}


def _make_pdf(path, pages: int):
    pdf = fitz.open()
    for i in range(pages):
        pdf.new_page().insert_text((72, 72), f"Page {i + 1}")
    pdf.save(path)
    pdf.close()


async def test_convert_pdf_to_one_png_per_page(tmp_path):
    _make_pdf(tmp_path / "a.pdf", pages=3)

    images = await converter.convert_to_images(
        str(tmp_path / "a.pdf"), str(tmp_path / "out"), dpi=50
    )

    assert [p.rsplit("/", 1)[-1] for p in images] == [
        "page_001.png",
        "page_002.png",
        "page_003.png",
    ]
    assert (tmp_path / "out" / "page_001.png").read_bytes()[:4] == b"\x89PNG"


async def test_convert_markdown_returns_no_images(tmp_path):
    (tmp_path / "a.md").write_text("# hi")

    assert await converter.convert_to_images(str(tmp_path / "a.md"), str(tmp_path / "out")) == []


async def test_convert_rejects_unsupported_extension(tmp_path):
    (tmp_path / "a.exe").write_bytes(b"MZ")

    with pytest.raises(ValueError, match="Unsupported file type"):
        await converter.convert_to_images(str(tmp_path / "a.exe"), str(tmp_path / "out"))


def test_office_error_message_shows_empty_streams():
    msg = converter._format_office_error(2, ["soffice", "--headless"], "timeout", "", "x")

    assert "attempt 2: timeout" in msg
    assert "stdout: <empty>" in msg
    assert "stderr: x" in msg


async def test_ocr_marks_pages_reports_progress_and_writes_cache(tmp_path, vision):
    images = []
    for i in range(2):
        p = tmp_path / f"page_{i}.png"
        p.write_bytes(b"img")
        images.append(str(p))
    progress = []

    async def on_progress(current, total):
        progress.append((current, total))

    text = await ocr_service.ocr_document(images, str(tmp_path / "cache.json"), "u", on_progress)

    assert text == "=== 第 1 頁 ===\n第 1 次辨識\n\n=== 第 2 頁 ===\n第 2 次辨識"
    assert progress == [(1, 2), (2, 2)]
    cache = json.loads((tmp_path / "cache.json").read_text(encoding="utf-8"))
    assert cache["1"]["model"] == "fake-vision"


async def test_ocr_reuses_cache_instead_of_calling_llm(tmp_path, vision):
    image = tmp_path / "p.png"
    image.write_bytes(b"img")
    (tmp_path / "cache.json").write_text(json.dumps({"1": {"text": "快取內容"}}), encoding="utf-8")

    text = await ocr_service.ocr_document([str(image)], str(tmp_path / "cache.json"), "u")

    assert text == "=== 第 1 頁 ===\n快取內容"
    assert vision["calls"] == []


async def test_ocr_failure_message_names_page_and_model(tmp_path, vision):
    image = tmp_path / "p.png"
    image.write_bytes(b"img")
    vision["state"]["error"] = TimeoutError("slow")

    with pytest.raises(RuntimeError) as exc:
        await ocr_service.ocr_document([str(image)], str(tmp_path / "cache.json"), "u")

    assert "page 1/1 (p.png)" in str(exc.value)
    assert "fake-vision" in str(exc.value)
    assert "no fallback provider" in str(exc.value)
    assert not (tmp_path / "cache.json").exists()


async def test_ocr_with_no_pages_returns_empty_text(tmp_path, vision):
    assert await ocr_service.ocr_document([], str(tmp_path / "cache.json"), "u") == ""
