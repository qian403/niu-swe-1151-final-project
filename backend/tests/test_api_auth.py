from app.services.security import create_refresh_token


# TC-R27 / QA-INS-001：/health/live
async def test_liveness(client):
    res = await client.get("/health/live")

    assert res.status_code == 200
    assert res.json()["status"] == "ok"


# TC-R01 / LA-FNR-001：首位 admin，後續 student
async def test_first_user_is_admin_and_later_users_are_students(register):
    admin = await register("alice")
    student = await register("bob")

    assert admin["user"]["role"] == "admin"
    assert student["user"]["role"] == "student"


# BE-FNR-001：拒絕重複帳號
async def test_register_rejects_duplicate_username_and_email(client, register):
    await register("alice")

    dup_name = await client.post(
        "/auth/register",
        json={"username": "alice", "email": "other@example.com", "password": "password123"},
    )
    dup_email = await client.post(
        "/auth/register",
        json={"username": "other", "email": "alice@example.com", "password": "password123"},
    )

    assert dup_name.status_code == 409
    assert dup_email.status_code == 409


# UI-FNR-001 / BE-FNR-001：格式不符
async def test_register_validates_password_length(client):
    res = await client.post(
        "/auth/register",
        json={"username": "alice", "email": "alice@example.com", "password": "short"},
    )

    assert res.status_code == 422


# TC-01 / TC-R01：正確帳密登入
async def test_login_with_username_or_email(client, register):
    await register("alice")

    by_name = await client.post(
        "/auth/login", json={"identifier": "alice", "password": "password123"}
    )
    by_email = await client.post(
        "/auth/login", json={"identifier": "alice@example.com", "password": "password123"}
    )

    assert by_name.status_code == 200
    assert by_email.status_code == 200
    assert "refresh_token" in by_name.cookies


# TC-01 / TC-R01：錯誤密碼 401
async def test_login_rejects_wrong_password(client, register):
    await register("alice")

    res = await client.post("/auth/login", json={"identifier": "alice", "password": "wrong-pass"})

    assert res.status_code == 401


# TC-02 / BE-STR-001：有效、過期、無效憑證
async def test_me_requires_valid_access_token(client, register):
    alice = await register("alice")

    ok = await client.get("/auth/me", headers=alice["headers"])
    missing = await client.get("/auth/me")
    garbage = await client.get("/auth/me", headers={"Authorization": "Bearer not-a-jwt"})
    refresh_as_access = await client.get(
        "/auth/me",
        headers={"Authorization": f"Bearer {create_refresh_token(alice['user']['id'])}"},
    )

    assert ok.status_code == 200
    assert ok.json()["username"] == "alice"
    assert missing.status_code == 401
    assert garbage.status_code == 401
    assert refresh_as_access.status_code == 401


# TC-02 / TC-R02：refresh cookie 換新 access token
async def test_refresh_issues_new_access_token_from_cookie(client, register):
    await register("alice")

    res = await client.post("/auth/refresh")

    assert res.status_code == 200
    assert res.json()["user"]["username"] == "alice"


# TC-02 / TC-R02：無 refresh cookie 401
async def test_refresh_without_cookie_is_unauthorized(client):
    res = await client.post("/auth/refresh")

    assert res.status_code == 401


async def test_change_password_requires_current_password(client, register):
    alice = await register("alice")

    wrong = await client.put(
        "/auth/me/password",
        json={"current_password": "nope-nope", "new_password": "newpassword123"},
        headers=alice["headers"],
    )
    ok = await client.put(
        "/auth/me/password",
        json={"current_password": "password123", "new_password": "newpassword123"},
        headers=alice["headers"],
    )
    login = await client.post(
        "/auth/login", json={"identifier": "alice", "password": "newpassword123"}
    )

    assert wrong.status_code == 403
    assert ok.status_code == 200
    assert login.status_code == 200


# TC-16 / TC-R03 / TC-NFR01：學生 403、未登入 401
async def test_admin_routes_reject_students(client, register):
    admin = await register("alice")
    student = await register("bob")

    as_admin = await client.get("/admin/users", headers=admin["headers"])
    as_student = await client.get("/admin/users", headers=student["headers"])
    anonymous = await client.get("/admin/users")

    assert as_admin.status_code == 200
    assert as_student.status_code == 403
    assert anonymous.status_code == 401


async def test_tc16_admin_actions_are_audited_and_students_blocked(client, register):
    admin = await register("alice")
    student = await register("bob")

    blocked = await client.put(
        f"/admin/users/{admin['id']}", json={"is_active": 0}, headers=student["headers"]
    )
    promoted = await client.put(
        f"/admin/users/{student['id']}", json={"role": "teacher"}, headers=admin["headers"]
    )
    logs = await client.get("/admin/audit-logs", headers=admin["headers"])
    student_logs = await client.get("/admin/audit-logs", headers=student["headers"])

    assert blocked.status_code == 403
    assert promoted.status_code == 200
    assert promoted.json()["role"] == "teacher"
    assert student_logs.status_code == 403
    assert any(
        log["action"] == "admin.user_update" and log["user_id"] == admin["id"]
        for log in logs.json()
    )
