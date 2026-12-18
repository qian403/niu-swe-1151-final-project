"""對齊《LearnAI 系統需求規格書（期末整合版）》的測試需求。

每個測試名稱以規格書編號開頭（LA-STR、BE-PER、TC-xx、TC-Rxx、TC-R14-xx、TC-NFRxx），
對照表見 docs/test-report.md。LLM、Redis、Celery 一律以假物件取代。
"""

import json
import time
from pathlib import Path
from unittest.mock import MagicMock

import fitz
import pytest
import yaml
from fastapi import HTTPException
from sqlalchemy import select, update

from app.config import settings
from app.models.database import SessionLocal
from app.models.tables import Quiz, SystemEvent, User
from app.services import converter
from app.services.chroma_service import ChromaService
from app.services.learning_service import LearningService
from app.services.llm_client import LLMClient
from app.tasks import document_tasks

FAKE_EMBEDDING = [0.1] * 8
PASSWORD = "password123"
REPO_ROOT = Path(__file__).resolve().parents[2]


# --- 共用假物件與小工具 ---


@pytest.fixture
def fake_llm(monkeypatch):
    """embed 回固定向量、vision 回固定文字、stream_chat 依序吐 token。"""
    state = {"tokens": ["排序", "是", "把資料排好"], "error": None, "prompts": []}

    async def fake_embed(self, texts, user_id=None):
        return [FAKE_EMBEDDING for _ in texts]

    async def fake_chat(self, messages, **kwargs):
        return messages[-1]["content"]

    async def fake_stream_chat(self, messages, **kwargs):
        state["prompts"].append(messages)
        if state["error"] is not None:
            raise state["error"]
        for token in state["tokens"]:
            yield token

    async def fake_vision(self, image_base64, prompt, user_id=None):
        return "OCR 辨識出的投影片文字。"

    async def fake_provider_summary(self, feature):
        return {"base_url": "http://fake", "model": "fake", "timeout": 30, "fallback_count": 0}

    async def fake_push(user_id, message):
        return None

    monkeypatch.setattr(LLMClient, "embed", fake_embed)
    monkeypatch.setattr(LLMClient, "chat", fake_chat)
    monkeypatch.setattr(LLMClient, "stream_chat", fake_stream_chat)
    monkeypatch.setattr(LLMClient, "vision", fake_vision)
    monkeypatch.setattr(LLMClient, "provider_summary", fake_provider_summary)
    monkeypatch.setattr(document_tasks, "push_to_user", fake_push)
    return state


def _events(text: str) -> tuple[list[dict], list[str]]:
    raw = [part[6:] for part in text.split("\n\n") if part.startswith("data: ")]
    return [json.loads(r) for r in raw if r != "[DONE]"], raw


async def _consent(client, headers):
    res = await client.post(
        "/legal/consent", json={"consent_type": "copyright_declaration"}, headers=headers
    )
    assert res.status_code == 200, res.text


async def _upload(client, headers, file):
    await _consent(client, headers)
    return await client.post("/documents/upload", files={"file": file}, headers=headers)


async def _login(client, username):
    res = await client.post("/auth/login", json={"identifier": username, "password": PASSWORD})
    assert res.status_code == 200, res.text
    return {"Authorization": f"Bearer {res.json()['access_token']}"}


def _pdf_bytes(pages: int) -> bytes:
    pdf = fitz.open()
    for i in range(pages):
        pdf.new_page().insert_text((72, 72), f"page {i + 1}")
    data = pdf.tobytes()
    pdf.close()
    return data


async def _insert_quiz(user_id: str, doc_ids: list[str], count: int = 3) -> str:
    questions = [
        {
            "type": "MC",
            "question": f"第 {i} 題",
            "options": ["A. 甲", "B. 乙", "C. 丙", "D. 丁"],
            "answer": "A. 甲",
            "explanation": f"解析{i}",
        }
        for i in range(count)
    ]
    async with SessionLocal() as db:
        quiz = Quiz(
            user_id=user_id,
            title="課程小考",
            doc_ids=json.dumps(doc_ids),
            config=json.dumps({"count": count}),
            questions=json.dumps(questions, ensure_ascii=False),
        )
        db.add(quiz)
        await db.commit()
        return quiz.id


def _mc(i: int, **override) -> dict:
    item = {
        "type": "MC",
        "question": f"題目 {i}",
        "options": [f"選項{i}-A", f"選項{i}-B", f"選項{i}-C", f"選項{i}-D"],
        "answer": f"選項{i}-A",
        "explanation": f"因為 {i}",
    }
    item.update(override)
    return item


# --- LA-STR-001 / BE-STR-001：教師與兩個學生的端到端流程（API 層） ---


async def test_la_str_001_teacher_and_two_students_end_to_end(client, register, fake_llm):
    await register("admin")
    teacher = await register("teacher", role="teacher")
    alice = await register("alice")
    bob = await register("bob")

    # 教師上傳並完成背景處理
    res = await _upload(
        client,
        teacher["headers"],
        ("ch1.md", "# 排序\n\n快速排序使用分治法。".encode(), "text/markdown"),
    )
    assert res.status_code == 200, res.text
    doc_id = res.json()["id"]
    await document_tasks._process_async(doc_id, teacher["id"])

    # 建課、共享、alice 加入；bob 不加入
    course = (
        await client.post("/courses", json={"title": "演算法"}, headers=teacher["headers"])
    ).json()
    share = await client.post(
        f"/courses/{course['id']}/documents", json={"doc_id": doc_id}, headers=teacher["headers"]
    )
    join = await client.post(
        "/courses/join", json={"join_code": course["join_code"]}, headers=alice["headers"]
    )
    assert (share.status_code, join.status_code) == (200, 200), (share.text, join.text)

    # alice 以共享教材問答，引用指向該文件
    session = await client.post(
        "/chat/sessions",
        json={"doc_ids": [doc_id], "course_id": course["id"]},
        headers=alice["headers"],
    )
    assert session.status_code == 200, session.text
    session_id = session.json()["id"]
    answer = await client.post(
        f"/chat/sessions/{session_id}/message",
        json={"content": "什麼是快速排序？"},
        headers=alice["headers"],
    )
    events, raw = _events(answer.text)
    citations = next(e["data"] for e in events if e["type"] == "citations")
    assert [c["doc_id"] for c in citations] == [doc_id]
    assert raw[-1] == "[DONE]"

    # alice 作答測驗
    quiz_id = await _insert_quiz(alice["id"], [doc_id])
    attempt = await client.post(
        f"/quiz/{quiz_id}/attempt",
        json={"answers": ["A. 甲", "B. 乙", "A. 甲"]},
        headers=alice["headers"],
    )
    assert attempt.status_code == 200, attempt.text

    # 重新登入仍查得回對話與作答
    alice_again = await _login(client, "alice")
    detail = await client.get(f"/chat/sessions/{session_id}", headers=alice_again)
    attempts = await client.get(f"/quiz/{quiz_id}/attempts", headers=alice_again)
    assert len(detail.json()["messages"]) == 2
    assert len(attempts.json()) == 1

    # 拒絕存取：未登入、跨帳號、未加入課程
    anonymous = await client.get(f"/documents/{doc_id}")
    bob_doc = await client.get(f"/documents/{doc_id}", headers=bob["headers"])
    bob_session = await client.get(f"/chat/sessions/{session_id}", headers=bob["headers"])
    bob_scope = await client.post(
        "/chat/sessions", json={"doc_ids": [doc_id]}, headers=bob["headers"]
    )
    assert anonymous.status_code == 401
    assert bob_doc.status_code == 404
    assert bob_session.status_code == 404
    assert bob_scope.status_code in (403, 404)


# --- TC-R02：登出後 refresh 失效 ---


async def test_tc_r02_logout_clears_refresh_cookie(client, register):
    alice = await register("alice")
    assert (await client.post("/auth/refresh")).status_code == 200

    logout = await client.post("/auth/logout", headers=alice["headers"])
    after = await client.post("/auth/refresh")

    assert logout.status_code == 200
    assert after.status_code == 401


# --- UI-STR-001：20 頁 PDF；TC-NFR04 / BE-PER-001：頁數上限 ---


async def test_ui_str_001_twenty_page_pdf_is_processed_to_ready(client, register, fake_llm):
    alice = await register("alice")
    res = await _upload(client, alice["headers"], ("slides.pdf", _pdf_bytes(20), "application/pdf"))
    doc_id = res.json()["id"]

    await document_tasks._process_async(doc_id, alice["id"])

    status = (await client.get(f"/documents/{doc_id}/status", headers=alice["headers"])).json()
    assert status["status"] == "ready"
    assert status["page_count"] == 20


async def test_tc_nfr04_pdf_pages_are_capped_at_max_pages(tmp_path, monkeypatch):
    # 預設 100 頁；這裡把上限調成 2 頁，用 3 頁 PDF 驗證截斷行為。
    assert settings.MAX_PAGES_PER_DOC == 100
    monkeypatch.setattr(settings, "MAX_PAGES_PER_DOC", 2)
    pdf = tmp_path / "a.pdf"
    pdf.write_bytes(_pdf_bytes(3))

    images = await converter.convert_to_images(str(pdf), str(tmp_path / "pages"))

    assert [Path(p).name for p in images] == ["page_001.png", "page_002.png"]


# --- TC-NFR04 / BE-PER-001：單檔 50 MB、每人 500 MB ---


def test_tc_nfr04_default_resource_limits():
    assert settings.MAX_UPLOAD_SIZE_MB == 50
    assert settings.DEFAULT_USER_QUOTA_MB == 500
    assert settings.MAX_PAGES_PER_DOC == 100


async def test_tc_nfr04_size_limit_boundary(client, register, monkeypatch):
    # 把上限調成 1 MB 測邊界：剛好 1 MB 接受、多 1 byte 拒絕（413）。
    monkeypatch.setattr(settings, "MAX_UPLOAD_SIZE_MB", 1)
    alice = await register("alice")
    limit = 1024 * 1024

    exact = await _upload(client, alice["headers"], ("a.md", b"a" * limit, "text/markdown"))
    over = await _upload(client, alice["headers"], ("b.md", b"a" * (limit + 1), "text/markdown"))

    assert exact.status_code == 200, exact.text
    assert over.status_code == 413
    docs = (await client.get("/documents", headers=alice["headers"])).json()
    assert [d["filename"] for d in docs] == ["a.md"]


async def test_tc_nfr04_user_storage_quota_exceeded(client, register):
    alice = await register("alice")
    async with SessionLocal() as db:
        await db.execute(update(User).where(User.id == alice["id"]).values(quota_mb=1))
        await db.commit()

    first = await _upload(client, alice["headers"], ("a.md", b"a" * 700_000, "text/markdown"))
    second = await _upload(client, alice["headers"], ("b.md", b"a" * 700_000, "text/markdown"))

    assert first.status_code == 200
    assert second.status_code == 413
    assert "Quota" in second.text


# --- TC-R06-B（BUG-C01）：空白教材不應變成可用 ready ---


@pytest.mark.xfail(
    strict=True,
    reason="BUG-C01：document_tasks.py 在沒有 chunk 時仍寫入 ready，需改功能程式才會通過",
)
async def test_tc_r06b_blank_markdown_should_not_become_ready(client, register, fake_llm):
    alice = await register("alice")
    res = await _upload(client, alice["headers"], ("blank.md", b"   \n\n  ", "text/markdown"))
    doc_id = res.json()["id"]

    await document_tasks._process_async(doc_id, alice["id"])

    status = (await client.get(f"/documents/{doc_id}/status", headers=alice["headers"])).json()
    assert status["status"] != "ready"


# --- TC-20 / AI-FNR-002：重建索引不重複 ---


async def test_tc20_reprocessing_does_not_duplicate_index(client, register, fake_llm):
    alice = await register("alice")
    text = "# 排序\n\n" + "快速排序使用分治法。" * 200
    res = await _upload(client, alice["headers"], ("notes.md", text.encode(), "text/markdown"))
    doc_id = res.json()["id"]

    await document_tasks._process_async(doc_id, alice["id"])
    first = await ChromaService().get_document_chunks(alice["id"], None, [doc_id])
    await document_tasks._process_async(doc_id, alice["id"])
    second = await ChromaService().get_document_chunks(alice["id"], None, [doc_id])

    status = (await client.get(f"/documents/{doc_id}/status", headers=alice["headers"])).json()
    assert len(first) > 1
    assert len(second) == len(first) == status["chunk_count"]
    assert all(c["metadata"]["page_num"] == 1 for c in second)


# --- TC-22 / AI-FNR-005：限流、空白提問 ---


async def test_tc22_rate_limited_llm_yields_error_then_done(client, register, fake_llm):
    alice = await register("alice")
    session_id = (await client.post("/chat/sessions", json={}, headers=alice["headers"])).json()[
        "id"
    ]
    fake_llm["error"] = RuntimeError("429 rate limit")

    res = await client.post(
        f"/chat/sessions/{session_id}/message", json={"content": "hi"}, headers=alice["headers"]
    )

    events, raw = _events(res.text)
    assert [e["type"] for e in events] == ["error"]
    assert raw[-1] == "[DONE]"
    async with SessionLocal() as db:
        logged = (
            (
                await db.execute(
                    select(SystemEvent).where(SystemEvent.event_type == "chat_stream_error")
                )
            )
            .scalars()
            .all()
        )
    assert len(logged) == 1


async def test_tc22_blank_question_is_rejected_before_llm(client, register, fake_llm):
    alice = await register("alice")
    session_id = (await client.post("/chat/sessions", json={}, headers=alice["headers"])).json()[
        "id"
    ]

    res = await client.post(
        f"/chat/sessions/{session_id}/message", json={"content": ""}, headers=alice["headers"]
    )

    assert res.status_code == 422
    assert fake_llm["prompts"] == []


# --- TC-R12 / AI-FNR-006：摘要生成並可重新取回 ---


async def test_tc_r12_summary_streams_and_can_be_retrieved(client, register, make_doc, fake_llm):
    alice = await register("alice")
    bob = await register("bob")
    doc_id = await make_doc(alice["id"], "排序是把資料依照順序排列。")
    fake_llm["tokens"] = ["## 重點\n", "- 排序"]

    res = await client.post(
        "/summary/stream",
        json={"doc_id": doc_id, "kind": "bullets", "count": 3},
        headers=alice["headers"],
    )
    events, raw = _events(res.text)
    saved = await client.get(f"/summary/{doc_id}", headers=alice["headers"])
    foreign = await client.get(f"/summary/{doc_id}", headers=bob["headers"])

    assert [e["type"] for e in events] == ["chunk", "chunk", "summary_meta"]
    assert raw[-1] == "[DONE]"
    assert "排序是把資料依照順序排列" in json.dumps(fake_llm["prompts"][0], ensure_ascii=False)
    assert saved.json()["content"] == "## 重點\n- 排序"
    assert saved.json()["id"] == events[-1]["data"]["summary_id"]
    assert foreign.status_code == 404


# --- TC-24 / AI-STR-001 / AI-FNR-007：題卡格式驗證 ---


async def test_tc24_five_valid_mc_questions_are_kept(client, register):
    alice = await register("alice")
    payload = json.dumps({"questions": [_mc(i) for i in range(5)]}, ensure_ascii=False)
    async with SessionLocal() as db:
        quiz = await LearningService(db).save_quiz(alice["id"], [], {"count": 5}, payload)
        questions = json.loads(quiz.questions)

    assert len(questions) == 5
    for q in questions:
        assert len(q["options"]) == 4
        assert q["answer"] in q["options"]
        assert q["explanation"]


async def test_tc24_invalid_questions_are_dropped(client, register):
    alice = await register("alice")
    bad = [
        _mc(1, options=["a", "b", "c"]),  # 不是四個選項
        _mc(2, options=["x", "x", "y", "z"]),  # 選項重複
        _mc(3, answer="不在選項裡"),  # 答案不在選項中
        _mc(4, explanation=""),  # 缺解析
        _mc(5, question=""),  # 缺題幹
    ]
    payload = json.dumps({"questions": [_mc(0), *bad]}, ensure_ascii=False)
    async with SessionLocal() as db:
        quiz = await LearningService(db).save_quiz(alice["id"], [], {"count": 6}, payload)

    assert [q["question"] for q in json.loads(quiz.questions)] == ["題目 0"]


async def test_tc24_broken_or_empty_quiz_json_is_not_delivered(client, register):
    alice = await register("alice")
    async with SessionLocal() as db:
        svc = LearningService(db)
        with pytest.raises(json.JSONDecodeError):
            await svc.save_quiz(alice["id"], [], {}, '```json\n{"questions": [')
        with pytest.raises(HTTPException) as no_valid:
            await svc.save_quiz(
                alice["id"], [], {}, json.dumps({"questions": [_mc(1, answer="?")]})
            )
        quizzes = (await db.execute(select(Quiz))).scalars().all()

    assert no_valid.value.status_code == 500
    assert quizzes == []


# TC-R14-03：缺一面的卡片略過，整批無效時回報錯誤
async def test_tc24_five_flashcards_saved_and_invalid_ones_rejected(client, register):
    alice = await register("alice")
    cards = [{"front": f"Q{i}", "back": f"A{i}", "source_page": i} for i in range(5)]
    cards.append({"front": "", "back": "沒有正面"})
    async with SessionLocal() as db:
        svc = LearningService(db)
        saved = await svc.save_flashcards(alice["id"], [], json.dumps({"cards": cards}))
        with pytest.raises(HTTPException) as none_valid:
            await svc.save_flashcards(alice["id"], [], json.dumps({"cards": [{"front": "x"}]}))

    assert [c.front for c in saved] == [f"Q{i}" for i in range(5)]
    assert [c.source_page for c in saved] == list(range(5))
    assert none_valid.value.status_code == 500


@pytest.mark.xfail(
    strict=True, reason="AI-FNR-007：save_flashcards 不會去除重複卡片，需改功能程式才會通過"
)
async def test_tc24_duplicate_flashcards_are_not_saved_twice(client, register):
    alice = await register("alice")
    cards = [{"front": "Big-O", "back": "複雜度"}, {"front": "Big-O", "back": "複雜度"}]
    async with SessionLocal() as db:
        saved = await LearningService(db).save_flashcards(
            alice["id"], [], json.dumps({"cards": cards})
        )

    assert len(saved) == 1


# --- TC-15：課程公告即時通知 ---


async def test_tc15_published_announcement_notifies_members(client, register, monkeypatch):
    from app.services import courses_service

    pushed: list[tuple[str, dict]] = []

    async def fake_push(user_id, message):
        pushed.append((user_id, message))

    monkeypatch.setattr(courses_service, "push_to_user", fake_push)
    teacher = await register("teacher", role="teacher")
    student = await register("student")
    course = (await client.post("/courses", json={"title": "x"}, headers=teacher["headers"])).json()
    await client.post(
        "/courses/join", json={"join_code": course["join_code"]}, headers=student["headers"]
    )
    pushed.clear()

    res = await client.post(
        f"/courses/{course['id']}/announcements",
        json={"title": "期中考", "content": "下週二"},
        headers=teacher["headers"],
    )

    assert res.status_code == 200
    assert student["id"] in {user_id for user_id, _ in pushed}


# --- TC-R17：學習目標保存與隔離 ---


async def test_tc_r17_learning_goal_persists_and_is_private(client, register, make_doc):
    alice = await register("alice")
    await register("bob")
    doc_id = await make_doc(alice["id"])
    created = await client.post(
        "/goals",
        json={"doc_id": doc_id, "title": "讀完第一章", "target_date": "2027-01-10"},
        headers=alice["headers"],
    )
    assert created.status_code == 200, created.text
    goal_id = created.json()["id"]

    alice_again = await _login(client, "alice")
    bob = await _login(client, "bob")
    mine = await client.get("/goals", headers=alice_again)
    theirs = await client.get("/goals", headers=bob)
    bob_edit = await client.put(f"/goals/{goal_id}", json={"title": "x"}, headers=bob)

    assert [g["id"] for g in mine.json()] == [goal_id]
    assert theirs.json() == []
    assert bob_edit.status_code == 404


# --- TC-R21：課程測驗、題庫審核、學習進度依權限 ---


async def test_tc_r21_course_quiz_question_bank_and_progress(client, register, make_doc):
    teacher = await register("teacher", role="teacher")
    student = await register("student")
    course = (await client.post("/courses", json={"title": "x"}, headers=teacher["headers"])).json()
    await client.post(
        "/courses/join", json={"join_code": course["join_code"]}, headers=student["headers"]
    )
    doc_id = await make_doc(teacher["id"])
    await client.post(
        f"/courses/{course['id']}/documents", json={"doc_id": doc_id}, headers=teacher["headers"]
    )
    quiz_id = await _insert_quiz(teacher["id"], [doc_id])
    base = f"/courses/{course['id']}"

    student_publish = await client.post(
        f"/quiz/{quiz_id}/publish/{course['id']}", json={}, headers=student["headers"]
    )
    publish = await client.post(
        f"/quiz/{quiz_id}/publish/{course['id']}",
        json={"title": "第一週小考"},
        headers=teacher["headers"],
    )
    student_quizzes = await client.get(f"{base}/quizzes", headers=student["headers"])
    bank = await client.get(f"{base}/question-bank", headers=teacher["headers"])
    student_bank = await client.get(f"{base}/question-bank", headers=student["headers"])
    progress = await client.get(f"{base}/progress", headers=teacher["headers"])
    student_progress = await client.get(f"{base}/progress", headers=student["headers"])

    assert student_publish.status_code == 403
    assert publish.status_code == 200, publish.text
    assert [q["course_publication"]["title"] for q in student_quizzes.json()] == ["第一週小考"]
    assert student_bank.status_code == 403
    assert student_progress.status_code == 403
    assert progress.status_code == 200
    assert student["id"] in json.dumps(progress.json())

    items = bank.json()["items"] if isinstance(bank.json(), dict) else bank.json()
    assert len(items) == 3
    review = await client.put(
        f"{base}/question-bank/{items[0]['id']}",
        json={"status": "approved"},
        headers=teacher["headers"],
    )
    student_review = await client.put(
        f"{base}/question-bank/{items[0]['id']}",
        json={"status": "rejected"},
        headers=student["headers"],
    )
    assert review.status_code == 200, review.text
    assert review.json()["status"] == "approved"
    assert student_review.status_code == 403


# --- TC-R22 / AI-EIR-002：後台 LLM 設定、稽核、金鑰遮蔽 ---


async def test_tc_r22_admin_llm_config_applies_is_audited_and_masks_keys(client, register):
    admin = await register("admin")
    student = await register("student")
    secret = "sk-test-SECRET-123"

    blocked = await client.put(
        "/admin/config", json={"chat": {"model": "x"}}, headers=student["headers"]
    )
    updated = await client.put(
        "/admin/config",
        json={"chat": {"model": "gpt-test", "api_key": secret}},
        headers=admin["headers"],
    )
    current = await client.get("/admin/config", headers=admin["headers"])
    logs = await client.get("/admin/audit-logs", headers=admin["headers"])
    async with SessionLocal() as db:
        applied = await LLMClient(db)._get_config("chat")

    assert blocked.status_code == 403
    assert updated.status_code == 200, updated.text
    assert current.json()["chat"]["model"] == "gpt-test"
    assert secret not in updated.text and secret not in current.text
    assert (applied["model"], applied["api_key"]) == ("gpt-test", secret)
    assert any(log["action"] == "admin.config_update" for log in logs.json())


# --- TC-R28 / AI-EIR-001：provider 逾時/限流時 fallback 並記錄 ---


async def test_tc_r28_fallback_provider_used_on_timeout_and_event_recorded(client):
    import httpx
    from openai import APITimeoutError

    calls: list[str] = []

    async def call(provider):
        calls.append(provider["model"])
        if provider["model"] == "primary":
            raise APITimeoutError(request=httpx.Request("POST", "http://primary"))
        return "ok"

    async with SessionLocal() as db:
        llm = LLMClient(db)
        result, provider = await llm._call_with_fallback(
            "chat",
            [
                {"model": "primary", "base_url": "http://p"},
                {"model": "backup", "base_url": "http://b"},
            ],
            call,
        )
        events = (
            (await db.execute(select(SystemEvent).where(SystemEvent.event_type == "llm_fallback")))
            .scalars()
            .all()
        )

    assert (result, provider["model"]) == ("ok", "backup")
    assert calls == ["primary", "backup"]
    assert len(events) == 1
    assert json.loads(events[0].detail)["reason"] == "APITimeoutError"


# --- TC-25 / TC-R27 / TC-NFR05 / QA-PER-001：CI 設定 ---


def test_tc_nfr05_ci_runs_backend_and_frontend_checks_on_push_and_pr():
    workflow = yaml.safe_load((REPO_ROOT / ".github/workflows/ci.yml").read_text())
    triggers = workflow.get("on", workflow.get(True))
    steps = {
        job: " ".join(step.get("run", "") for step in spec["steps"])
        for job, spec in workflow["jobs"].items()
    }

    assert "main" in triggers["push"]["branches"]
    assert "pull_request" in triggers
    assert "ruff check" in steps["backend"] and "pytest" in steps["backend"]
    for cmd in ("npm run lint", "npm test", "npm run build"):
        assert cmd in steps["frontend"]


# --- TC-NFR06 / LA-PER-001：測試環境參考值（非正式效能驗收） ---


def _p95(samples: list[float]) -> float:
    ordered = sorted(samples)
    return ordered[max(0, int(len(ordered) * 0.95 + 0.5) - 1)]


async def test_tc_nfr06_reference_latency_in_test_env(client, register, make_doc, fake_llm):
    alice = await register("alice")
    for i in range(5):
        await make_doc(alice["id"], f"教材 {i}", filename=f"n{i}.md")
    session_id = (await client.post("/chat/sessions", json={}, headers=alice["headers"])).json()[
        "id"
    ]

    api_times, first_chunk_times = [], []
    for _ in range(20):
        start = time.perf_counter()
        res = await client.get("/documents", headers=alice["headers"])
        api_times.append(time.perf_counter() - start)
        assert res.status_code == 200

    for _ in range(20):
        start = time.perf_counter()
        async with client.stream(
            "POST",
            f"/chat/sessions/{session_id}/message",
            json={"content": "排序"},
            headers=alice["headers"],
        ) as res:
            first = None
            async for line in res.aiter_lines():
                if first is None and line.startswith("data: ") and '"chunk"' in line:
                    first = time.perf_counter() - start
            first_chunk_times.append(first)

    assert len(first_chunk_times) == 20 and None not in first_chunk_times
    assert _p95(api_times) <= 1.0
    assert _p95(first_chunk_times) <= 5.0


# =====================================================================
# 期末整合版新增／細化的驗收條件（附錄 A、附錄 B.4、B.5）
# =====================================================================


async def _course_with_student(client, register, make_doc):
    """教師建課並分享一份 ready 教材，學生加入課程。"""
    teacher = await register("teacher", role="teacher")
    student = await register("student")
    course = (await client.post("/courses", json={"title": "x"}, headers=teacher["headers"])).json()
    await client.post(
        "/courses/join", json={"join_code": course["join_code"]}, headers=student["headers"]
    )
    doc_id = await make_doc(teacher["id"])
    shared = await client.post(
        f"/courses/{course['id']}/documents", json={"doc_id": doc_id}, headers=teacher["headers"]
    )
    assert shared.status_code == 200, shared.text
    return teacher, student, course, doc_id


async def _new_card(client, headers, front="Big-O", back="漸進複雜度", **extra):
    res = await client.post(
        "/flashcards", json={"front": front, "back": back, **extra}, headers=headers
    )
    assert res.status_code == 200, res.text
    return res.json()


# --- TC-R14-01 / R14.01：閃卡教材選擇（未選 400、數量 0/51 回 422、課程教材、越權 404） ---


async def test_tc_r14_01_flashcard_job_document_selection_and_count(
    client, register, make_doc, monkeypatch
):
    from app.routers import flashcards

    task = MagicMock()
    monkeypatch.setattr(flashcards, "run_generation_task", task)
    teacher, student, course, course_doc = await _course_with_student(client, register, make_doc)
    outsider = await register("outsider")
    own_doc = await make_doc(student["id"])

    none_selected = await client.post(
        "/flashcards/jobs", json={"doc_ids": []}, headers=student["headers"]
    )
    zero = await client.post(
        "/flashcards/jobs", json={"doc_ids": [own_doc], "count": 0}, headers=student["headers"]
    )
    too_many = await client.post(
        "/flashcards/jobs", json={"doc_ids": [own_doc], "count": 51}, headers=student["headers"]
    )
    personal = await client.post(
        "/flashcards/jobs", json={"doc_ids": [own_doc], "count": 50}, headers=student["headers"]
    )
    from_course = await client.post(
        "/flashcards/jobs",
        json={"doc_ids": [course_doc], "course_id": course["id"]},
        headers=student["headers"],
    )
    foreign = await client.post(
        "/flashcards/jobs", json={"doc_ids": [course_doc]}, headers=outsider["headers"]
    )

    assert none_selected.status_code == 400
    assert (zero.status_code, too_many.status_code) == (422, 422)
    assert personal.status_code == 200, personal.text
    assert from_course.status_code == 200, from_course.text
    assert foreign.status_code == 404
    assert task.delay.call_count == 2


# --- TC-R14-04 / R14.04：本人編輯正反面與頁碼、單筆刪除後清單不再顯示 ---


async def test_tc_r14_04_owner_can_edit_and_delete_cards(client, register):
    alice = await register("alice")
    keep = await _new_card(client, alice["headers"], front="保留")
    gone = await _new_card(client, alice["headers"], front="刪掉")

    edited = await client.put(
        f"/flashcards/{keep['id']}",
        json={"front": "什麼是 Big-O？", "back": "上界", "source_page": 3},
        headers=alice["headers"],
    )
    deleted = await client.delete(f"/flashcards/{gone['id']}", headers=alice["headers"])
    cards = (await client.get("/flashcards", headers=alice["headers"])).json()

    assert edited.status_code == 200, edited.text
    assert deleted.status_code == 200
    assert [(c["front"], c["back"], c["source_page"]) for c in cards] == [
        ("什麼是 Big-O？", "上界", 3)
    ]


# --- TC-R14-05 / R14.05：錯題轉卡（原題為正面，答案＋解析為背面，只取指定測驗的本人錯題） ---


async def test_tc_r14_05_wrong_answers_become_flashcards(client, register, make_doc):
    alice = await register("alice")
    bob = await register("bob")
    doc_id = await make_doc(alice["id"])
    quiz_a = await _insert_quiz(alice["id"], [doc_id])
    quiz_b = await _insert_quiz(alice["id"], [doc_id])
    bob_quiz = await _insert_quiz(bob["id"], [])
    right, wrong = "A. 甲", "B. 乙"
    for quiz_id, headers in ((quiz_a, alice), (quiz_b, alice), (bob_quiz, bob)):
        res = await client.post(
            f"/quiz/{quiz_id}/attempt",
            json={"answers": {"0": right, "1": wrong, "2": right}},
            headers=headers["headers"],
        )
        assert res.status_code == 200, res.text

    created = await client.post(
        "/flashcards/from-wrongbook", json={"quiz_id": quiz_a}, headers=alice["headers"]
    )
    alice_cards = (await client.get("/flashcards", headers=alice["headers"])).json()
    bob_cards = (await client.get("/flashcards", headers=bob["headers"])).json()

    assert created.status_code == 200, created.text
    assert [(c["front"], c["back"], c["doc_id"]) for c in created.json()] == [
        ("第 1 題", "A. 甲\n\n解析：解析1", doc_id)
    ]
    assert [c["id"] for c in alice_cards] == [created.json()[0]["id"]]
    assert bob_cards == []


# --- TC-R14-07 / R14.07：難易係數下限 1.3 ---


async def test_tc_r14_07_ease_factor_never_below_1_3(client, register):
    alice = await register("alice")
    card = await _new_card(client, alice["headers"])

    results = []
    for _ in range(10):
        res = await client.post(
            f"/flashcards/{card['id']}/review", json={"quality": 0}, headers=alice["headers"]
        )
        results.append(res.json())

    assert min(r["ease_factor"] for r in results) == pytest.approx(1.3)
    assert results[-1]["ease_factor"] == pytest.approx(1.3)
    assert {(r["repetition"], r["interval_days"]) for r in results} == {(0, 1)}


# --- TC-R14-10 / R14.10：同一張卡存為筆記兩次只留一筆，保留來源 ---


async def test_tc_r14_10_saving_same_card_to_notes_keeps_one(client, register, make_doc):
    alice = await register("alice")
    doc_id = await make_doc(alice["id"])
    body = {
        "content": "Q: Big-O\nA: 漸進複雜度",
        "doc_id": doc_id,
        "source_page": 2,
        "source_type": "flashcard",
    }

    first = await client.post("/notes", json=body, headers=alice["headers"])
    second = await client.post("/notes", json=body, headers=alice["headers"])
    notes = (await client.get("/notes", headers=alice["headers"])).json()

    assert first.status_code == second.status_code == 200
    assert first.json()["id"] == second.json()["id"]
    assert [(n["doc_id"], n["source_page"], n["source_type"]) for n in notes] == [
        (doc_id, 2, "flashcard")
    ]


# --- TC-R15 / R15：展開節點只新增所選分支，其他階層不變，重新開啟仍可讀到 ---


async def test_tc_r15_expand_only_appends_to_selected_branch(client, register, make_doc, fake_llm):
    from app.services.mindmap_tree_service import MindmapTreeService

    alice = await register("alice")
    bob = await register("bob")
    doc_id = await make_doc(alice["id"], "排序有快速排序與合併排序。")
    tree_json = json.dumps(
        {"root": {"title": "排序", "children": [{"title": "快速排序"}, {"title": "合併排序"}]}},
        ensure_ascii=False,
    )
    async with SessionLocal() as db:
        artifact = await MindmapTreeService(db).save_tree(alice["id"], doc_id, tree_json)
    before = (await client.get(f"/mindmap/{doc_id}", headers=alice["headers"])).json()
    quick, merge = before["tree"]["root"]["children"]
    fake_llm["tokens"] = [
        json.dumps(
            {"children": [{"title": "選樞紐", "source_refs": [{"page": 1}]}, {"title": "分割"}]},
            ensure_ascii=False,
        )
    ]

    res = await client.post(
        f"/mindmap/{artifact.id}/nodes/{quick['id']}/expand/stream",
        json={"max_children": 5},
        headers=alice["headers"],
    )
    bob_res = await client.post(
        f"/mindmap/{artifact.id}/nodes/{quick['id']}/expand/stream",
        json={},
        headers=bob["headers"],
    )
    after = (await client.get(f"/mindmap/{doc_id}", headers=alice["headers"])).json()
    events, _ = _events(res.text)
    bob_events, _ = _events(bob_res.text)
    quick_after, merge_after = after["tree"]["root"]["children"]

    assert [e["type"] for e in events][-1] == "mindmap_patch"
    assert [c["title"] for c in quick_after["children"]] == ["選樞紐", "分割"]
    assert quick_after["children"][0]["source_refs"][0]["page_num"] == 1
    assert merge_after == merge
    assert after["tree"]["root"]["title"] == before["tree"]["root"]["title"]
    assert bob_events[-1]["type"] == "error"


# --- TC-R16 / R16：匯出限所選文件的個人筆記 ---


async def test_tc_r16_note_export_limited_to_selected_document(client, register, make_doc):
    alice = await register("alice")
    bob = await register("bob")
    doc_a = await make_doc(alice["id"], filename="a.md")
    doc_b = await make_doc(alice["id"], filename="b.md")
    await client.post(
        "/notes", json={"content": "A 的重點", "doc_id": doc_a}, headers=alice["headers"]
    )
    await client.post(
        "/notes", json={"content": "B 的重點", "doc_id": doc_b}, headers=alice["headers"]
    )
    await client.post("/notes", json={"content": "沒有文件的筆記"}, headers=alice["headers"])

    export = await client.get(f"/notes/export/{doc_a}", headers=alice["headers"])
    bob_export = await client.get(f"/notes/export/{doc_a}", headers=bob["headers"])

    assert export.status_code == 200
    assert "A 的重點" in export.text
    assert "B 的重點" not in export.text
    assert "沒有文件的筆記" not in export.text
    assert bob_export.status_code == 404


# --- TC-R18 / R18：課程擁有者不能被移除 ---


async def test_tc_r18_course_owner_cannot_be_removed(client, register, make_doc):
    teacher, student, course, _ = await _course_with_student(client, register, make_doc)
    base = f"/courses/{course['id']}/members"

    remove_owner = await client.delete(f"{base}/{teacher['id']}", headers=teacher["headers"])
    student_removes_owner = await client.delete(
        f"{base}/{teacher['id']}", headers=student["headers"]
    )
    remove_student = await client.delete(f"{base}/{student['id']}", headers=teacher["headers"])
    members = (await client.get(base, headers=teacher["headers"])).json()

    assert remove_owner.status_code == 400
    assert student_removes_owner.status_code == 403
    assert remove_student.status_code == 200
    assert [m["user_id"] for m in members] == [teacher["id"]]


# --- TC-R20 / R20：求助的內部備註不對學生公開 ---


async def test_tc_r20_internal_help_notes_hidden_from_students(client, register, make_doc):
    teacher, student, course, _ = await _course_with_student(client, register, make_doc)
    url = f"/courses/{course['id']}/help-requests"
    req = (await client.post(url, json={"title": "看不懂遞迴"}, headers=student["headers"])).json()
    comments = f"{url}/{req['id']}/comments"

    internal = await client.post(
        comments,
        json={"message": "內部：這位同學上週也問過", "internal": True},
        headers=teacher["headers"],
    )
    public = await client.post(
        comments, json={"message": "看講義第 3 頁"}, headers=teacher["headers"]
    )
    student_internal = await client.post(
        comments, json={"message": "我也想寫內部備註", "internal": True}, headers=student["headers"]
    )
    student_view = (await client.get(url, headers=student["headers"])).json()[0]
    teacher_view = (await client.get(url, headers=teacher["headers"])).json()[0]

    def messages(view):
        return [e["message"] for e in view["events"] if e["event_type"] == "comment"]

    assert (internal.status_code, public.status_code) == (200, 200)
    assert student_internal.status_code == 403
    assert messages(student_view) == ["看講義第 3 頁"]
    assert "內部：這位同學上週也問過" in messages(teacher_view)


# --- TC-R21 / R21：課程測驗的開放時間、截止時間與作答次數限制 ---


async def test_tc_r21_course_quiz_window_and_attempt_limit(client, register, make_doc):
    from datetime import UTC, datetime, timedelta

    teacher, student, course, doc_id = await _course_with_student(client, register, make_doc)
    future = (datetime.now(UTC) + timedelta(days=1)).isoformat()
    past = (datetime.now(UTC) - timedelta(days=1)).isoformat()

    async def publish(**settings_):
        quiz_id = await _insert_quiz(teacher["id"], [doc_id])
        res = await client.post(
            f"/quiz/{quiz_id}/publish/{course['id']}", json=settings_, headers=teacher["headers"]
        )
        assert res.status_code == 200, res.text
        return quiz_id

    async def attempt(quiz_id):
        return await client.post(
            f"/quiz/{quiz_id}/attempt", json={"answers": ["A. 甲"] * 3}, headers=student["headers"]
        )

    not_open = await publish(available_from=future)
    once = await publish(attempt_limit=1)
    twice = await publish(attempt_limit=2, due_at=past)

    early = await attempt(not_open)
    first = await attempt(once)
    second = await attempt(once)
    late = [await attempt(twice) for _ in range(3)]

    assert early.status_code == 403
    assert first.status_code == 200, first.text
    assert second.status_code == 403
    assert [r.status_code for r in late] == [200, 200, 403]
    assert late[0].json()["policy"]["is_late"] is True


# --- TC-R23 / R23：匯出下載連結有效 24 小時 ---


async def test_tc_r23_export_link_expires_after_24_hours(client, register):
    from datetime import UTC, datetime, timedelta

    alice = await register("alice")
    requested = await client.post("/auth/me/export-request", headers=alice["headers"])
    expires = datetime.fromisoformat(requested.json()["expires_at"])
    within = await client.get("/auth/me/export-download", headers=alice["headers"])

    async with SessionLocal() as db:
        await db.execute(
            update(User)
            .where(User.id == alice["id"])
            .values(export_expires_at=(datetime.now(UTC) - timedelta(seconds=1)).isoformat())
        )
        await db.commit()
    expired = await client.get("/auth/me/export-download", headers=alice["headers"])

    assert 23.9 < (expires - datetime.now(UTC)) / timedelta(hours=1) <= 24
    assert within.status_code == 200
    assert expired.status_code == 410


# --- TC-R12 / R12：全文與條列摘要各產生一次，重開後都要取得回來 ---


@pytest.mark.xfail(
    strict=True,
    reason="R12：摘要只以 summary 一種類型保存，GET /summary/{doc_id} 只回最新一份，"
    "後產生的條列摘要會蓋掉全文摘要，需改功能程式才會通過",
)
async def test_tc_r12_full_and_bullet_summaries_both_retrievable(
    client, register, make_doc, fake_llm
):
    alice = await register("alice")
    doc_id = await make_doc(alice["id"], "排序是把資料依照順序排列。")

    fake_llm["tokens"] = ["全文摘要"]
    await client.post(
        "/summary/stream", json={"doc_id": doc_id, "kind": "full"}, headers=alice["headers"]
    )
    fake_llm["tokens"] = ["- 條列摘要"]
    await client.post(
        "/summary/stream", json={"doc_id": doc_id, "kind": "bullets"}, headers=alice["headers"]
    )
    full = await client.get(f"/summary/{doc_id}", params={"kind": "full"}, headers=alice["headers"])
    bullets = await client.get(
        f"/summary/{doc_id}", params={"kind": "bullets"}, headers=alice["headers"]
    )

    assert full.json()["content"] == "全文摘要"
    assert bullets.json()["content"] == "- 條列摘要"
