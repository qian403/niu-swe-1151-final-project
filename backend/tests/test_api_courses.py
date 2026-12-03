"""SRS 附錄 B：TC-06、TC-13、TC-14、TC-15。"""


async def _course(client, teacher, title="軟體工程"):
    res = await client.post("/courses", json={"title": title}, headers=teacher["headers"])
    assert res.status_code == 200, res.text
    return res.json()


async def _join(client, user, code):
    return await client.post("/courses/join", json={"join_code": code}, headers=user["headers"])


async def _members(client, course_id, user):
    res = await client.get(f"/courses/{course_id}/members", headers=user["headers"])
    assert res.status_code == 200, res.text
    return res.json()


# --- TC-13 課程加入 ---


async def test_tc13_only_teacher_or_admin_can_create_course(client, register):
    await register("admin")  # 第一個註冊者是 admin
    teacher = await register("teacher", role="teacher")
    student = await register("student")

    assert (
        await client.post("/courses", json={"title": "x"}, headers=student["headers"])
    ).status_code == 403
    course = await _course(client, teacher)
    assert course["join_code"]


async def test_tc13_join_with_valid_invalid_and_duplicate_code(client, register):
    teacher = await register("teacher", role="teacher")
    student = await register("student")
    course = await _course(client, teacher)

    invalid = await _join(client, student, "ZZZZZZ")
    valid = await _join(client, student, course["join_code"].lower())  # 大小寫不敏感
    duplicate = await _join(client, student, course["join_code"])
    members = await _members(client, course["id"], teacher)

    assert invalid.status_code == 404
    assert valid.status_code == 200
    assert duplicate.status_code == 200
    student_rows = [m for m in members if m["user_id"] == student["id"]]
    assert len(student_rows) == 1
    assert student_rows[0]["role"] == "student"


async def test_tc13_non_member_cannot_view_course(client, register):
    teacher = await register("teacher", role="teacher")
    outsider = await register("outsider")
    course = await _course(client, teacher)

    res = await client.get(f"/courses/{course['id']}", headers=outsider["headers"])
    listed = await client.get("/courses", headers=outsider["headers"])

    assert res.status_code == 403
    assert listed.json() == []


# --- TC-06 共享與取消共享 ---


async def test_tc06_shared_document_visible_to_members_until_unshared(client, register, make_doc):
    teacher = await register("teacher", role="teacher")
    student = await register("student")
    outsider = await register("outsider")
    course = await _course(client, teacher)
    await _join(client, student, course["join_code"])
    doc_id = await make_doc(teacher["id"], "共享教材。")

    before = await client.get(f"/documents/{doc_id}", headers=student["headers"])
    shared = await client.post(
        f"/courses/{course['id']}/documents", json={"doc_id": doc_id}, headers=teacher["headers"]
    )
    member_read = await client.get(f"/documents/{doc_id}", headers=student["headers"])
    outsider_read = await client.get(f"/documents/{doc_id}", headers=outsider["headers"])
    student_cannot_modify = await client.delete(f"/documents/{doc_id}", headers=student["headers"])
    unshared = await client.delete(
        f"/courses/{course['id']}/documents/{doc_id}", headers=teacher["headers"]
    )
    after = await client.get(f"/documents/{doc_id}", headers=student["headers"])
    owner_still = await client.get(f"/documents/{doc_id}", headers=teacher["headers"])

    assert before.status_code == 404
    assert shared.json()["added"] == 1
    assert member_read.status_code == 200
    assert outsider_read.status_code == 404
    assert student_cannot_modify.status_code == 404
    assert unshared.status_code == 200
    assert after.status_code == 404
    assert owner_still.status_code == 200


async def test_tc06_reshare_reactivates_existing_link(client, register, make_doc):
    teacher = await register("teacher", role="teacher")
    course = await _course(client, teacher)
    doc_id = await make_doc(teacher["id"])
    url = f"/courses/{course['id']}/documents"

    await client.post(url, json={"doc_id": doc_id}, headers=teacher["headers"])
    again = await client.post(url, json={"doc_id": doc_id}, headers=teacher["headers"])
    await client.delete(f"{url}/{doc_id}", headers=teacher["headers"])
    reshare = await client.post(url, json={"doc_id": doc_id}, headers=teacher["headers"])

    assert again.json()["skipped"] == 1
    assert reshare.json()["reactivated"] == 1


async def test_tc06_leaving_course_revokes_shared_access(client, register, make_doc):
    teacher = await register("teacher", role="teacher")
    student = await register("student")
    course = await _course(client, teacher)
    await _join(client, student, course["join_code"])
    doc_id = await make_doc(teacher["id"])
    await client.post(
        f"/courses/{course['id']}/documents", json={"doc_id": doc_id}, headers=teacher["headers"]
    )

    left = await client.post(f"/courses/{course['id']}/leave", headers=student["headers"])
    after = await client.get(f"/documents/{doc_id}", headers=student["headers"])

    assert left.status_code == 200
    assert after.status_code == 404


# --- TC-14 共享資格 ---


async def test_tc14_cannot_share_others_or_unready_documents(client, register, make_doc):
    teacher = await register("teacher", role="teacher")
    other = await register("other", role="teacher")
    course = await _course(client, teacher)
    url = f"/courses/{course['id']}/documents"
    others_doc = await make_doc(other["id"])
    processing_doc = await make_doc(teacher["id"], status="ocr_processing")

    share_others = await client.post(url, json={"doc_id": others_doc}, headers=teacher["headers"])
    share_processing = await client.post(
        url, json={"doc_id": processing_doc}, headers=teacher["headers"]
    )
    owner_view = await client.get(f"/documents/{others_doc}", headers=other["headers"])

    assert share_others.status_code == 404
    assert share_processing.status_code == 404
    assert owner_view.status_code == 200


async def test_tc14_student_member_cannot_share_into_course(client, register, make_doc):
    teacher = await register("teacher", role="teacher")
    student = await register("student")
    course = await _course(client, teacher)
    await _join(client, student, course["join_code"])
    doc_id = await make_doc(student["id"])

    res = await client.post(
        f"/courses/{course['id']}/documents", json={"doc_id": doc_id}, headers=student["headers"]
    )

    assert res.status_code == 403


async def test_tc14_ta_can_share_own_ready_document(client, register, make_doc):
    teacher = await register("teacher", role="teacher")
    ta = await register("assistant")
    course = await _course(client, teacher)
    await _join(client, ta, course["join_code"])
    promote = await client.put(
        f"/courses/{course['id']}/members/{ta['id']}",
        json={"role": "ta"},
        headers=teacher["headers"],
    )
    doc_id = await make_doc(ta["id"])

    res = await client.post(
        f"/courses/{course['id']}/documents", json={"doc_id": doc_id}, headers=ta["headers"]
    )

    assert promote.status_code == 200, promote.text
    assert res.status_code == 200
    assert res.json()["added"] == 1


# --- TC-15 課程互動 ---


async def test_tc15_announcements_drafts_hidden_from_students(client, register):
    teacher = await register("teacher", role="teacher")
    student = await register("student")
    course = await _course(client, teacher)
    await _join(client, student, course["join_code"])
    url = f"/courses/{course['id']}/announcements"

    published = await client.post(
        url, json={"title": "期中考", "content": "下週二"}, headers=teacher["headers"]
    )
    draft = await client.post(
        url,
        json={"title": "草稿", "content": "還沒好", "status": "draft"},
        headers=teacher["headers"],
    )
    student_post = await client.post(
        url, json={"title": "x", "content": "y"}, headers=student["headers"]
    )
    student_view = await client.get(url, headers=student["headers"])
    teacher_view = await client.get(url, headers=teacher["headers"])

    assert published.status_code == 200
    assert draft.status_code == 200
    assert student_post.status_code == 403
    assert [a["title"] for a in student_view.json()] == ["期中考"]
    assert {a["title"] for a in teacher_view.json()} == {"期中考", "草稿"}


async def test_tc15_assignment_publish_and_submit(client, register):
    teacher = await register("teacher", role="teacher")
    student = await register("student")
    course = await _course(client, teacher)
    await _join(client, student, course["join_code"])
    url = f"/courses/{course['id']}/assignments"

    assignment = (
        await client.post(url, json={"title": "讀第一章"}, headers=teacher["headers"])
    ).json()
    draft = (
        await client.post(
            url, json={"title": "草稿作業", "status": "draft"}, headers=teacher["headers"]
        )
    ).json()
    submit = await client.post(
        f"{url}/{assignment['id']}/submit", json={"response": "讀完了"}, headers=student["headers"]
    )
    submit_draft = await client.post(
        f"{url}/{draft['id']}/submit", json={"response": "x"}, headers=student["headers"]
    )
    student_view = await client.get(url, headers=student["headers"])

    assert submit.status_code == 200, submit.text
    assert submit_draft.status_code == 404
    assert [a["title"] for a in student_view.json()] == ["讀第一章"]


async def test_tc15_help_requests_visible_only_to_author_and_staff(client, register):
    teacher = await register("teacher", role="teacher")
    alice = await register("alice")
    bob = await register("bob")
    course = await _course(client, teacher)
    for s in (alice, bob):
        await _join(client, s, course["join_code"])
    url = f"/courses/{course['id']}/help-requests"

    created = await client.post(
        url, json={"title": "看不懂遞迴", "content": "求救"}, headers=alice["headers"]
    )
    bob_view = await client.get(url, headers=bob["headers"])
    alice_view = await client.get(url, headers=alice["headers"])
    teacher_view = await client.get(url, headers=teacher["headers"])
    resolved = await client.put(
        f"{url}/{created.json()['id']}",
        json={"status": "resolved", "resolution_summary": "看講義第 3 頁"},
        headers=teacher["headers"],
    )
    bob_update = await client.put(
        f"{url}/{created.json()['id']}", json={"status": "open"}, headers=bob["headers"]
    )

    assert created.status_code == 200, created.text
    assert bob_view.json() == []
    assert [r["title"] for r in alice_view.json()] == ["看不懂遞迴"]
    assert [r["title"] for r in teacher_view.json()] == ["看不懂遞迴"]
    assert resolved.status_code == 200, resolved.text
    assert resolved.json()["status"] == "resolved"
    assert bob_update.status_code in (403, 404)
