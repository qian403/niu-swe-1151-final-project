"""SRS 附錄 B：TC-03、TC-04、TC-05、TC-18。"""

from app.config import settings
from app.services.chroma_service import ChromaService

MD = ("notes.md", b"# Chapter 1\n\nSorting.", "text/markdown")


async def _consent(client, headers):
    res = await client.post(
        "/legal/consent", json={"consent_type": "copyright_declaration"}, headers=headers
    )
    assert res.status_code == 200, res.text


async def _chunk_doc_ids(user_id: str) -> set[str]:
    chunks = await ChromaService().get_document_chunks(user_id, None, [])
    return {c["metadata"]["doc_id"] for c in chunks}


# --- TC-03 / TC-04 上傳 ---


async def test_tc03_upload_requires_copyright_consent(client, register):
    alice = await register("alice")

    res = await client.post("/documents/upload", files={"file": MD}, headers=alice["headers"])

    assert res.status_code == 403
    assert res.json()["detail"]["code"] == "consent_required"


async def test_tc03_upload_supported_formats_queues_processing(client, register, no_celery):
    alice = await register("alice")
    await _consent(client, alice["headers"])
    files = [
        ("notes.md", b"# hi", "text/markdown"),
        ("slides.pdf", b"%PDF-1.4", "application/pdf"),
        (
            "deck.pptx",
            b"PK",
            "application/vnd.openxmlformats-officedocument.presentationml.presentation",
        ),
        (
            "paper.docx",
            b"PK",
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        ),
    ]

    types = []
    for f in files:
        res = await client.post("/documents/upload", files={"file": f}, headers=alice["headers"])
        assert res.status_code == 200, res.text
        body = res.json()
        assert body["status"] != "ready"
        types.append(body["file_type"])
        status = await client.get(f"/documents/{body['id']}/status", headers=alice["headers"])
        assert status.status_code == 200

    assert types == ["md", "pdf", "pptx", "docx"]
    assert no_celery.apply_async.call_count == 4


async def test_tc04_rejects_unsupported_file_type(client, register, no_celery):
    alice = await register("alice")
    await _consent(client, alice["headers"])

    res = await client.post(
        "/documents/upload",
        files={"file": ("virus.exe", b"MZ", "application/octet-stream")},
        headers=alice["headers"],
    )
    listed = await client.get("/documents", headers=alice["headers"])

    assert res.status_code == 400
    assert listed.json() == []
    no_celery.apply_async.assert_not_called()


async def test_tc04_rejects_file_over_size_limit(client, register, monkeypatch):
    alice = await register("alice")
    await _consent(client, alice["headers"])
    monkeypatch.setattr(settings, "MAX_UPLOAD_SIZE_MB", 1)

    res = await client.post(
        "/documents/upload",
        files={"file": ("big.md", b"a" * (1024 * 1024 + 1), "text/markdown")},
        headers=alice["headers"],
    )
    listed = await client.get("/documents", headers=alice["headers"])

    assert res.status_code == 413
    assert listed.json() == []


async def test_tc04_rejects_when_too_many_documents_processing(client, register, make_doc):
    alice = await register("alice")
    await _consent(client, alice["headers"])
    for _ in range(10):
        await make_doc(alice["id"], status="ocr_processing")

    res = await client.post("/documents/upload", files={"file": MD}, headers=alice["headers"])

    assert res.status_code == 429


# --- TC-05 私人資源隔離 ---


async def test_tc05_private_document_is_isolated(client, register, make_doc):
    alice = await register("alice")
    bob = await register("bob")
    doc_id = await make_doc(alice["id"], "Alice 的私人教材。")

    bob_list = await client.get("/documents", headers=bob["headers"])
    attempts = [
        await client.get(f"/documents/{doc_id}", headers=bob["headers"]),
        await client.get(f"/documents/{doc_id}/content", headers=bob["headers"]),
        await client.get(f"/documents/{doc_id}/status", headers=bob["headers"]),
        await client.post(f"/documents/{doc_id}/archive", headers=bob["headers"]),
        await client.delete(f"/documents/{doc_id}", headers=bob["headers"]),
    ]
    alice_get = await client.get(f"/documents/{doc_id}", headers=alice["headers"])

    assert bob_list.json() == []
    assert [r.status_code for r in attempts] == [404] * 5
    assert alice_get.status_code == 200
    assert alice_get.json()["status"] == "ready"
    assert await _chunk_doc_ids(alice["id"]) == {doc_id}


async def test_tc05_documents_require_login(client):
    assert (await client.get("/documents")).status_code == 401


# --- TC-18 封存與刪除 ---


async def _shared_course(client, register, make_doc):
    teacher = await register("teacher", role="teacher")
    student = await register("student")
    doc_id = await make_doc(teacher["id"], "共享教材。")
    course = (
        await client.post("/courses", json={"title": "SE"}, headers=teacher["headers"])
    ).json()
    await client.post(
        "/courses/join", json={"join_code": course["join_code"]}, headers=student["headers"]
    )
    res = await client.post(
        f"/courses/{course['id']}/documents", json={"doc_id": doc_id}, headers=teacher["headers"]
    )
    assert res.status_code == 200, res.text
    return teacher, student, doc_id


async def test_tc18_archive_revokes_course_sharing_and_restore_keeps_it_revoked(
    client, register, make_doc
):
    teacher, student, doc_id = await _shared_course(client, register, make_doc)
    assert (await client.get(f"/documents/{doc_id}", headers=student["headers"])).status_code == 200

    archived = await client.post(f"/documents/{doc_id}/archive", headers=teacher["headers"])
    student_after = await client.get(f"/documents/{doc_id}", headers=student["headers"])
    restored = await client.post(f"/documents/{doc_id}/restore", headers=teacher["headers"])
    student_after_restore = await client.get(f"/documents/{doc_id}", headers=student["headers"])

    assert archived.json()["status"] == "archived"
    assert student_after.status_code == 404
    assert restored.json()["status"] == "ready"
    # 封存時共享已失效，還原不會自動恢復共享，要重新分享。
    assert student_after_restore.status_code == 404


async def test_tc18_archive_rejects_documents_still_processing(client, register, make_doc):
    alice = await register("alice")
    doc_id = await make_doc(alice["id"], status="embedding")

    res = await client.post(f"/documents/{doc_id}/archive", headers=alice["headers"])

    assert res.status_code == 400


async def test_tc18_delete_removes_record_files_and_vectors(client, register, make_doc):
    alice = await register("alice")
    doc_id = await make_doc(alice["id"])
    doc_dir = settings.upload_path / alice["id"] / doc_id
    doc_dir.mkdir(parents=True)
    (doc_dir / "original.md").write_text("x")

    res = await client.delete(f"/documents/{doc_id}", headers=alice["headers"])
    after = await client.get(f"/documents/{doc_id}", headers=alice["headers"])

    assert res.status_code == 200
    assert after.status_code == 404
    assert not doc_dir.exists()
    assert await _chunk_doc_ids(alice["id"]) == set()
