import io
import json
import zipfile
from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock

import pytest
from sqlalchemy import select

from app.models.database import SessionLocal
from app.models.tables import Quiz, User
from app.services.generation_service import GenerationService

PASSWORD = "password123"  # 與 conftest.register 的預設密碼相同


async def _card(client, headers, front="Big-O", back="漸進複雜度"):
    res = await client.post("/flashcards", json={"front": front, "back": back}, headers=headers)
    assert res.status_code == 200, res.text
    return res.json()


async def _review(client, headers, card_id, quality):
    return await client.post(
        f"/flashcards/{card_id}/review", json={"quality": quality}, headers=headers
    )


def _due_in_days(card) -> float:
    due = datetime.fromisoformat(card["next_review"])
    return (due - datetime.now(UTC)) / timedelta(days=1)


# TC-10 / TC-R14 / TC-R14-07：評分 5、5、4、1 → 間隔 1、6、16、1 日，最後次數歸零
async def test_tc10_flashcard_review_updates_sm2_schedule(client, register):
    alice = await register("alice")
    card = await _card(client, alice["headers"])

    first = (await _review(client, alice["headers"], card["id"], 5)).json()
    second = (await _review(client, alice["headers"], card["id"], 5)).json()
    third = (await _review(client, alice["headers"], card["id"], 4)).json()
    forgot = (await _review(client, alice["headers"], card["id"], 1)).json()

    assert (card["repetition"], card["interval_days"], card["ease_factor"]) == (0, 1, 2.5)
    assert (first["repetition"], first["interval_days"]) == (1, 1)
    assert first["ease_factor"] == pytest.approx(2.6)
    assert (second["repetition"], second["interval_days"]) == (2, 6)
    assert 5.9 < _due_in_days(second) <= 6
    assert (third["repetition"], third["interval_days"]) == (3, round(6 * 2.7))
    assert (forgot["repetition"], forgot["interval_days"]) == (0, 1)
    assert forgot["ease_factor"] < third["ease_factor"]
    assert 0.9 < _due_in_days(forgot) <= 1


# TC-10 / TC-R14-06 / TC-R14-09：他人評分/編輯/刪除 404、訪客 401、quality=6 回 422
async def test_tc10_flashcards_are_private_to_owner(client, register):
    alice = await register("alice")
    bob = await register("bob")
    card = await _card(client, alice["headers"])

    review = await _review(client, bob["headers"], card["id"], 5)
    edit = await client.put(
        f"/flashcards/{card['id']}", json={"front": "hacked"}, headers=bob["headers"]
    )
    delete = await client.delete(f"/flashcards/{card['id']}", headers=bob["headers"])
    bob_list = await client.get("/flashcards", headers=bob["headers"])
    alice_list = await client.get("/flashcards", headers=alice["headers"])
    missing = await _review(client, alice["headers"], "does-not-exist", 5)
    anonymous = await client.post(f"/flashcards/{card['id']}/review", json={"quality": 5})
    invalid = await _review(client, alice["headers"], card["id"], 6)

    assert (review.status_code, edit.status_code, delete.status_code) == (404, 404, 404)
    assert bob_list.json() == []
    assert alice_list.json()[0]["front"] == "Big-O"
    assert alice_list.json()[0]["repetition"] == 0
    assert missing.status_code == 404
    assert anonymous.status_code == 401
    assert invalid.status_code == 422


async def _insert_quiz(user_id: str, count: int = 5) -> str:
    questions = [
        {
            "type": "SA",
            "question": f"第 {i} 題",
            "answer": f"答案{i}",
            "explanation": f"解析{i}",
        }
        for i in range(count)
    ]
    async with SessionLocal() as db:
        quiz = Quiz(
            user_id=user_id,
            title="排序小考",
            doc_ids="[]",
            config=json.dumps({"count": count}),
            questions=json.dumps(questions, ensure_ascii=False),
        )
        db.add(quiz)
        await db.commit()
        return quiz.id


# TC-11 / TC-R13：五題答對三題得 0.6，錯題本記錄兩題
async def test_tc11_quiz_score_and_wrongbook(client, register):
    alice = await register("alice")
    quiz_id = await _insert_quiz(alice["id"])
    answers = {"0": "答案0", "1": "錯", "2": "答案2", "3": "錯", "4": "答案4"}

    attempt = await client.post(
        f"/quiz/{quiz_id}/attempt", json={"answers": answers}, headers=alice["headers"]
    )
    wrongbook = await client.get("/quiz/wrongbook", headers=alice["headers"])
    attempts = await client.get(f"/quiz/{quiz_id}/attempts", headers=alice["headers"])

    assert attempt.status_code == 200, attempt.text
    assert attempt.json()["total_score"] == pytest.approx(3 / 5)
    items = wrongbook.json()
    assert sorted(item["question_index"] for item in items) == [1, 3]
    assert {item["answer"] for item in items} == {"答案1", "答案3"}
    assert {item["submitted_answer"] for item in items} == {"錯"}
    assert len(attempts.json()) == 1


async def test_tc11_quiz_is_private_to_owner(client, register):
    alice = await register("alice")
    bob = await register("bob")
    quiz_id = await _insert_quiz(alice["id"])
    await client.post(
        f"/quiz/{quiz_id}/attempt", json={"answers": ["x"] * 5}, headers=alice["headers"]
    )

    get = await client.get(f"/quiz/{quiz_id}", headers=bob["headers"])
    attempt = await client.post(
        f"/quiz/{quiz_id}/attempt", json={"answers": ["答案0"]}, headers=bob["headers"]
    )
    bob_wrongbook = await client.get("/quiz/wrongbook", headers=bob["headers"])
    bob_list = await client.get("/quiz", headers=bob["headers"])

    assert get.status_code == 404
    assert attempt.status_code == 404
    assert bob_wrongbook.json() == []
    assert bob_list.json() == []


async def _login(client, username):
    res = await client.post("/auth/login", json={"identifier": username, "password": PASSWORD})
    assert res.status_code == 200, res.text
    return {"Authorization": f"Bearer {res.json()['access_token']}"}


async def test_tc12_learning_data_persists_across_relogin_and_stays_private(client, register):
    alice = await register("alice")
    await register("bob")
    note = await client.post("/notes", json={"content": "堆積排序筆記"}, headers=alice["headers"])
    card = await _card(client, alice["headers"])
    await _review(client, alice["headers"], card["id"], 5)
    await client.post("/auth/logout", headers=alice["headers"])

    alice_again = await _login(client, "alice")
    bob_headers = await _login(client, "bob")
    notes = await client.get("/notes", headers=alice_again)
    cards = await client.get("/flashcards", headers=alice_again)
    bob_notes = await client.get("/notes", headers=bob_headers)
    bob_cards = await client.get("/flashcards", headers=bob_headers)

    assert [n["id"] for n in notes.json()] == [note.json()["id"]]
    assert [(c["id"], c["repetition"]) for c in cards.json()] == [(card["id"], 1)]
    assert bob_notes.json() == []
    assert bob_cards.json() == []


async def _user(user_id: str) -> User:
    async with SessionLocal() as db:
        return (await db.execute(select(User).where(User.id == user_id))).scalar_one()


async def test_tc17_delete_request_and_cancel_only_affect_caller(client, register):
    alice = await register("alice")
    bob = await register("bob")

    requested = await client.post("/auth/me/delete-request", headers=alice["headers"])
    alice_pending = await _user(alice["id"])
    bob_untouched = await _user(bob["id"])
    cancelled = await client.post("/auth/me/delete-cancel", headers=alice["headers"])
    alice_cancelled = await _user(alice["id"])

    assert requested.status_code == 200
    body = requested.json()
    assert len(body["confirmation_code"]) == 6
    scheduled = datetime.fromisoformat(body["deletion_scheduled_at"])
    assert 29 < (scheduled - datetime.now(UTC)) / timedelta(days=1) <= 30
    assert alice_pending.deletion_confirm_code == body["confirmation_code"]
    assert bob_untouched.deletion_requested_at is None
    assert cancelled.json() == {"ok": True}
    assert alice_cancelled.deletion_scheduled_at is None
    assert alice_cancelled.is_active == 1


async def test_tc17_delete_confirm_requires_own_code_and_deactivates_only_caller(client, register):
    alice = await register("alice")
    bob = await register("bob")
    alice_code = (await client.post("/auth/me/delete-request", headers=alice["headers"])).json()[
        "confirmation_code"
    ]
    await client.post("/auth/me/delete-request", headers=bob["headers"])

    wrong = await client.post(
        "/auth/me/delete-confirm",
        json={"confirmation_code": "not-a-code"},
        headers=alice["headers"],
    )
    # Bob 拿 Alice 的確認碼只能作用在 Bob 自己身上，且碼不同所以失敗。
    bob_with_alice_code = await client.post(
        "/auth/me/delete-confirm",
        json={"confirmation_code": alice_code},
        headers=bob["headers"],
    )
    confirmed = await client.post(
        "/auth/me/delete-confirm",
        json={"confirmation_code": alice_code},
        headers=alice["headers"],
    )
    alice_me = await client.get("/auth/me", headers=alice["headers"])
    bob_me = await client.get("/auth/me", headers=bob["headers"])

    assert wrong.status_code == 400
    assert bob_with_alice_code.status_code == 400
    assert confirmed.status_code == 200
    assert alice_me.status_code == 401
    assert bob_me.status_code == 200
    assert (await _user(alice["id"])).is_active == 0
    assert (await _user(bob["id"])).is_active == 1


async def test_tc17_export_contains_only_callers_data(client, register):
    alice = await register("alice")
    bob = await register("bob")
    await client.post("/notes", json={"content": "alice 的筆記"}, headers=alice["headers"])
    await client.post("/notes", json={"content": "bob 的筆記"}, headers=bob["headers"])

    before = await client.get("/auth/me/export-download", headers=alice["headers"])
    requested = await client.post("/auth/me/export-request", headers=alice["headers"])
    download = await client.get("/auth/me/export-download", headers=alice["headers"])
    bob_download = await client.get("/auth/me/export-download", headers=bob["headers"])

    assert before.status_code == 404
    assert requested.json()["ok"] is True
    assert download.status_code == 200
    assert download.headers["content-type"] == "application/zip"
    with zipfile.ZipFile(io.BytesIO(download.content)) as zf:
        profile = json.loads(zf.read("profile.json"))
        notes = json.loads(zf.read("notes.json"))
    assert profile["id"] == alice["id"]
    assert [n["content"] for n in notes] == ["alice 的筆記"]
    assert bob_download.status_code == 404


@pytest.fixture
def dispatched(monkeypatch):
    from app.routers import quiz

    task = MagicMock()
    monkeypatch.setattr(quiz, "run_generation_task", task)
    return task


# TC-19 / TC-R24 / TC-R14-02 / TC-NFR03：重開頁面可依任務編號取回進度與結果
async def test_tc19_generation_task_recoverable_after_page_reload(
    client, register, make_doc, dispatched
):
    alice = await register("alice")
    bob = await register("bob")
    doc_id = await make_doc(alice["id"])

    created = await client.post(
        "/quiz/jobs", json={"doc_ids": [doc_id], "count": 5}, headers=alice["headers"]
    )
    task_id = created.json()["id"]
    async with SessionLocal() as db:
        svc = GenerationService(db)
        await svc.mark_running(task_id)
        await svc.update_progress(task_id, 2, message="生成題目中")

    # 重新整理頁面：重新列出進行中任務並讀取單一任務。
    active = await client.get("/generation/tasks", headers=alice["headers"])
    detail = await client.get(f"/generation/tasks/{task_id}", headers=alice["headers"])
    bob_active = await client.get("/generation/tasks", headers=bob["headers"])
    bob_detail = await client.get(f"/generation/tasks/{task_id}", headers=bob["headers"])

    assert created.status_code == 200, created.text
    assert created.json()["status"] == "queued"
    dispatched.delay.assert_called_once_with(task_id)
    assert [t["id"] for t in active.json()] == [task_id]
    task = detail.json()
    assert task["status"] == "running"
    assert task["kind"] == "quiz"
    assert task["input"]["doc_ids"] == [doc_id]
    assert task["progress"] == {"current": 2, "total": 3, "percent": 67, "message": "生成題目中"}
    assert bob_active.json() == []
    assert bob_detail.status_code == 404


async def test_tc19_finished_task_leaves_active_list_but_stays_retrievable(
    client, register, make_doc, dispatched
):
    alice = await register("alice")
    doc_id = await make_doc(alice["id"])
    task_id = (
        await client.post("/quiz/jobs", json={"doc_ids": [doc_id]}, headers=alice["headers"])
    ).json()["id"]
    async with SessionLocal() as db:
        await GenerationService(db).mark_failed(task_id, "LLM timeout")

    active = await client.get("/generation/tasks", headers=alice["headers"])
    history = await client.get(
        "/generation/tasks", params={"active_only": False}, headers=alice["headers"]
    )
    detail = await client.get(f"/generation/tasks/{task_id}", headers=alice["headers"])

    assert active.json() == []
    assert [t["id"] for t in history.json()] == [task_id]
    assert detail.json()["status"] == "failed"
    assert detail.json()["error"] == "LLM timeout"
    assert detail.json()["finished_at"] is not None


# TC-19 / TC-R24 / TC-R14-01：越權文件在派送前回 404
async def test_tc19_generation_jobs_reject_foreign_documents_before_dispatch(
    client, register, make_doc, dispatched, monkeypatch
):
    from app.routers import flashcards

    flashcard_task = MagicMock()
    monkeypatch.setattr(flashcards, "run_generation_task", flashcard_task)
    alice = await register("alice")
    bob = await register("bob")
    doc_id = await make_doc(alice["id"])

    quiz_job = await client.post("/quiz/jobs", json={"doc_ids": [doc_id]}, headers=bob["headers"])
    flashcard_job = await client.post(
        "/flashcards/jobs", json={"doc_ids": [doc_id]}, headers=bob["headers"]
    )
    bob_tasks = await client.get("/generation/tasks", headers=bob["headers"])

    assert quiz_job.status_code == 404
    assert flashcard_job.status_code == 404
    dispatched.delay.assert_not_called()
    flashcard_task.delay.assert_not_called()
    assert bob_tasks.json() == []


async def test_tc17_purge_only_removes_confirmed_deletions(client, register):
    from app.services.privacy_service import PrivacyService

    requested_only = await register("alice")
    confirmed = await register("bob")
    await client.post("/auth/me/delete-request", headers=requested_only["headers"])
    code = (await client.post("/auth/me/delete-request", headers=confirmed["headers"])).json()[
        "confirmation_code"
    ]
    await client.post(
        "/auth/me/delete-confirm", json={"confirmation_code": code}, headers=confirmed["headers"]
    )
    past = (datetime.now(UTC) - timedelta(days=1)).isoformat()
    async with SessionLocal() as db:
        for user_id in (requested_only["id"], confirmed["id"]):
            user = await db.get(User, user_id)
            user.deletion_scheduled_at = past
        await db.commit()

    async with SessionLocal() as db:
        purged = await PrivacyService(db).purge_due_users()
        await db.commit()
    async with SessionLocal() as db:
        remaining = {u.id for u in (await db.execute(select(User))).scalars()}

    assert purged == 1
    assert requested_only["id"] in remaining
    assert confirmed["id"] not in remaining
