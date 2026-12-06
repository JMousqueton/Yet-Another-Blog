from conftest import ADMIN_EMAIL, ADMIN_PASSWORD


def test_admin_requires_login(client):
    resp = client.get("/admin/dashboard")
    assert resp.status_code == 302
    assert "/admin/login" in resp.headers["Location"]


def test_login_page_renders(client):
    assert client.get("/admin/login").status_code == 200


def test_login_success(client):
    resp = client.post("/admin/login", data={"email": ADMIN_EMAIL, "password": ADMIN_PASSWORD})
    assert resp.status_code == 302
    assert client.get("/admin/dashboard").status_code == 200


def test_login_wrong_password(client):
    resp = client.post("/admin/login", data={"email": ADMIN_EMAIL, "password": "nope"})
    assert resp.status_code == 200
    assert client.get("/admin/dashboard").status_code == 302


def test_login_unknown_email(client):
    resp = client.post("/admin/login", data={"email": "ghost@example.com", "password": "x"})
    assert resp.status_code == 200


def test_logout_requires_post(admin_client):
    assert admin_client.get("/admin/logout").status_code == 405
    admin_client.post("/admin/logout")
    assert admin_client.get("/admin/dashboard").status_code == 302
