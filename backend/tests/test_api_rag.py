import asyncio
import json

import pytest
from sqlalchemy import select

from app.models.database import SessionLocal
from app.models.tables import RAGRun
from app.services.llm_client import LLMClient

FAKE_EMBEDDING = [0.1] * 8  # 與 conftest.make_doc 寫入的向量同維度
SECRET = "SECRET-A-42"
TOKENS = ["排序", "是", "把資料排好"]


@pytest.fixture
def llm(monkeypatch):
    """取代 LLMClient：embed 回傳固定向量、stream_chat 吐固定 token 並記錄 messages。"""
    calls: list[list[dict]] = []
    state = {"error": None}

    async def fake_embed(self, texts, user_id=None):
        return [FAKE_EMBEDDING for _ in texts]

    async def fake_chat(self, messages, **kwargs):
        return messages[-1]["content"]

    async def fake_stream_chat(self, messages, **kwargs):
        calls.append(messages)
        if state["error"] is not None:
            raise state["error"]
        for token in TOKENS:
            yield token

    monkeypatch.setattr(LLMClient, "embed", fake_embed)
    monkeypatch.setattr(LLMClient, "chat", fake_chat)
    monkeypatch.setattr(LLMClient, "stream_chat", fake_stream_chat)

    class Recorder:
        def fail_with(self, exc):
            state["error"] = exc

        @property
        def prompts(self):
            return [json.dumps(m, ensure_ascii=False) for m in calls]

        @property
        def system_prompts(self):
            return [m[0]["content"] for m in calls]

    return Recorder()


def _events(text: str) -> tuple[list[dict], list[str]]:
    lines = [part for part in text.split("\n\n") if part.startswith("data: ")]
    raw = [line[6:] for line in lines]
    return [json.loads(r) for r in raw if r != "[DONE]"], raw


async def _session(client, headers, **body):
    res = await client.post("/chat/sessions", json=body, headers=headers)
    assert res.status_code == 200, res.text
    return res.json()["id"]


async def _ask(client, headers, session_id, content="什麼是排序？"):
    res = await client.post(
        f"/chat/sessions/{session_id}/message", json={"content": content}, headers=headers
    )
    assert res.status_code == 200, res.text
    events, raw = _events(res.text)
    return res, events, raw


def _citations(events):
    return next(e["data"] for e in events if e["type"] == "citations")


async def test_tc07_other_user_cannot_scope_session_to_foreign_document(client, register, make_doc):
    alice = await register("alice")
    bob = await register("bob")
    doc_id = await make_doc(alice["id"], f"機密內容 {SECRET}")

    res = await client.post("/chat/sessions", json={"doc_ids": [doc_id]}, headers=bob["headers"])

    # 實作回 400「文件已不可用」而非 403/404，但重點是拒絕且不洩漏存在與否。
    assert res.status_code in (400, 403, 404)
    assert SECRET not in res.text


async def test_tc07_rag_retrieval_never_leaks_other_users_chunks(client, register, make_doc, llm):
    alice = await register("alice")
    bob = await register("bob")
    alice_doc = await make_doc(alice["id"], f"機密內容 {SECRET}")
    session_id = await _session(client, bob["headers"])

    _, events, _ = await _ask(client, bob["headers"], session_id)

    citations = _citations(events)
    assert len(llm.prompts) == 1
    assert SECRET not in llm.prompts[0]
    assert citations == []
    assert alice_doc not in json.dumps(events)


async def test_tc07_owner_retrieves_own_document_as_positive_control(
    client, register, make_doc, llm
):
    alice = await register("alice")
    await register("bob")
    alice_doc = await make_doc(alice["id"], f"機密內容 {SECRET}")
    session_id = await _session(client, alice["headers"])

    _, events, _ = await _ask(client, alice["headers"], session_id)

    citations = _citations(events)
    assert SECRET in llm.system_prompts[0]
    assert [c["doc_id"] for c in citations] == [alice_doc]
    assert citations[0]["scope"] == "personal"


async def test_tc08_streaming_contract_and_message_persisted(client, register, make_doc, llm):
    alice = await register("alice")
    doc_id = await make_doc(alice["id"], "排序是把資料依照順序排列。")
    session_id = await _session(client, alice["headers"], doc_ids=[doc_id])

    res, events, raw = await _ask(client, alice["headers"], session_id, "什麼是排序？")
    detail = await client.get(f"/chat/sessions/{session_id}", headers=alice["headers"])

    assert res.headers["content-type"].startswith("text/event-stream")
    assert [e["content"] for e in events if e["type"] == "chunk"] == TOKENS
    assert _citations(events)[0]["doc_id"] == doc_id
    assert raw[-1] == "[DONE]"
    messages = detail.json()["messages"]
    assert [(m["role"], m["content"]) for m in messages] == [
        ("user", "什麼是排序？"),
        ("assistant", "".join(TOKENS)),
    ]
    assert messages[1]["citations"][0]["doc_id"] == doc_id


async def test_tc08_other_user_cannot_post_to_foreign_session(client, register, llm):
    alice = await register("alice")
    bob = await register("bob")
    session_id = await _session(client, alice["headers"])

    res = await client.post(
        f"/chat/sessions/{session_id}/message", json={"content": "hi"}, headers=bob["headers"]
    )
    detail = await client.get(f"/chat/sessions/{session_id}", headers=bob["headers"])
    anonymous = await client.post(f"/chat/sessions/{session_id}/message", json={"content": "hi"})

    assert res.status_code == 404
    assert detail.status_code == 404
    assert anonymous.status_code == 401
    assert llm.prompts == []


async def test_tc09_strict_mode_without_context_uses_strict_prompt(client, register, llm):
    alice = await register("alice")
    session_id = await _session(client, alice["headers"], mode="strict")

    _, events, raw = await _ask(client, alice["headers"], session_id, "火星的首都是哪裡？")

    system = llm.system_prompts[0]
    assert "你只能根據「參考資料」回答" in system
    assert "目前文件中沒有足夠資訊回答" in system
    assert "目前沒有可用的參考資料" in system
    assert _citations(events) == []
    assert raw[-1] == "[DONE]"
    async with SessionLocal() as db:
        run = (await db.execute(select(RAGRun).where(RAGRun.session_id == session_id))).scalar_one()
    assert (run.mode, run.prompt_name) == ("strict", "rag_strict")


async def test_tc22_llm_timeout_yields_error_event_then_done(client, register, make_doc, llm):
    alice = await register("alice")
    await make_doc(alice["id"], "排序是把資料依照順序排列。")
    session_id = await _session(client, alice["headers"])
    llm.fail_with(TimeoutError("upstream timeout"))

    res, events, raw = await asyncio.wait_for(_ask(client, alice["headers"], session_id), 5)
    detail = await client.get(f"/chat/sessions/{session_id}", headers=alice["headers"])

    assert res.status_code == 200
    assert [e["type"] for e in events] == ["error"]
    assert events[0]["code"] == "llm_error"
    assert "錯誤代碼" in events[0]["message"]
    assert raw[-1] == "[DONE]"
    assert detail.json()["messages"] == []


async def test_tc22_no_ready_documents_answers_without_citations(client, register, make_doc, llm):
    alice = await register("alice")
    await make_doc(alice["id"], "尚未處理完成", status="ocr_processing")
    session_id = await _session(client, alice["headers"])

    _, events, raw = await _ask(client, alice["headers"], session_id)

    # 沒有可檢索的內容時：仍呼叫 LLM，但 context 明確標示無參考資料、citations 為空。
    assert "目前沒有可用的參考資料" in llm.system_prompts[0]
    assert _citations(events) == []
    assert [e["type"] for e in events].count("error") == 0
    assert raw[-1] == "[DONE]"
