async def _create_note(client, headers, content="排序演算法筆記"):
    res = await client.post("/notes", json={"content": content}, headers=headers)
    assert res.status_code == 200, res.text
    return res.json()


# TC-R16：筆記新增、修改、刪除
async def test_notes_crud(client, register):
    alice = await register("alice")

    note = await _create_note(client, alice["headers"])
    updated = await client.put(
        f"/notes/{note['id']}", json={"content": "改過的筆記"}, headers=alice["headers"]
    )
    listed = await client.get("/notes", headers=alice["headers"])
    deleted = await client.delete(f"/notes/{note['id']}", headers=alice["headers"])
    after = await client.get("/notes", headers=alice["headers"])

    assert updated.status_code == 200
    assert updated.json()["content"] == "改過的筆記"
    assert [n["id"] for n in listed.json()] == [note["id"]]
    assert deleted.status_code == 200
    assert after.json() == []


# TC-R16：筆記搜尋
async def test_notes_search_filters_by_content(client, register):
    alice = await register("alice")
    await _create_note(client, alice["headers"], "快速排序")
    await _create_note(client, alice["headers"], "二元搜尋樹")

    res = await client.get("/notes", params={"q": "排序"}, headers=alice["headers"])

    assert [n["content"] for n in res.json()] == ["快速排序"]


# TC-R16 / TC-05：他人筆記不可讀改刪
async def test_notes_are_isolated_between_users(client, register):
    alice = await register("alice")
    bob = await register("bob")
    note = await _create_note(client, alice["headers"])

    bob_list = await client.get("/notes", headers=bob["headers"])
    bob_update = await client.put(
        f"/notes/{note['id']}", json={"content": "hacked"}, headers=bob["headers"]
    )
    bob_delete = await client.delete(f"/notes/{note['id']}", headers=bob["headers"])
    alice_list = await client.get("/notes", headers=alice["headers"])

    assert bob_list.json() == []
    assert bob_update.status_code == 404
    assert bob_delete.status_code == 404
    assert alice_list.json()[0]["content"] == "排序演算法筆記"


# TC-R16：404 與 401
async def test_notes_reject_missing_note_and_anonymous_access(client, register):
    alice = await register("alice")

    missing = await client.put(
        "/notes/does-not-exist", json={"content": "x"}, headers=alice["headers"]
    )
    anonymous = await client.get("/notes")

    assert missing.status_code == 404
    assert anonymous.status_code == 401


# TC-R16 / BE-FNR-007：不可關聯他人文件
async def test_note_cannot_reference_another_users_document(client, register):
    await register("alice")
    bob = await register("bob")

    res = await client.post(
        "/notes", json={"content": "x", "doc_id": "someone-elses-doc"}, headers=bob["headers"]
    )

    assert res.status_code in (403, 404)
