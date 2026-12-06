import pyotp
import pytest

from conftest import ADMIN_EMAIL, ADMIN_PASSWORD

SECRET = pyotp.random_base32()


@pytest.fixture
def totp_admin(db):
    db.execute("UPDATE authors SET totp_secret = ?, totp_enabled = 1 WHERE email = ?", (SECRET, ADMIN_EMAIL))
    db.commit()
    return pyotp.TOTP(SECRET)


def login(client):
    return client.post("/admin/login", data={"email": ADMIN_EMAIL, "password": ADMIN_PASSWORD})


def test_password_alone_does_not_log_in_when_2fa_is_on(client, totp_admin):
    resp = login(client)
    assert resp.status_code == 302 and "2fa-verify" in resp.headers["Location"]
    assert client.get("/admin").status_code == 302


def test_correct_code_completes_login(client, totp_admin):
    login(client)
    resp = client.post("/admin/2fa-verify", data={"code": totp_admin.now()})
    assert resp.status_code == 302
    assert client.get("/admin").status_code == 200


def test_wrong_code_is_rejected(client, totp_admin):
    login(client)
    resp = client.post("/admin/2fa-verify", data={"code": "000000"})
    assert resp.status_code == 200
    assert client.get("/admin").status_code == 302


def test_a_code_cannot_be_replayed(app, client, totp_admin):
    login(client)
    code = totp_admin.now()
    assert client.post("/admin/2fa-verify", data={"code": code}).status_code == 302
    second = app.test_client()
    login(second)
    second.post("/admin/2fa-verify", data={"code": code})
    assert second.get("/admin").status_code == 302


def test_verify_page_needs_a_pending_login(client):
    resp = client.get("/admin/2fa-verify")
    assert resp.status_code == 302 and "/admin/login" in resp.headers["Location"]


def test_enable_2fa_end_to_end(admin_client, app, db):
    page = admin_client.post("/admin/2fa/setup", data={"action": "enable"})
    assert page.status_code == 200
    with admin_client.session_transaction() as s:
        secret = s["temp_totp_secret"]
    assert admin_client.post("/admin/2fa/setup", data={"action": "verify", "code": "000000"}).status_code == 302
    assert db.execute("SELECT totp_enabled FROM authors WHERE email = ?", (ADMIN_EMAIL,)).fetchone()[0] == 0
    admin_client.post("/admin/2fa/setup", data={"action": "verify", "code": pyotp.TOTP(secret).now()})
    row = db.execute("SELECT totp_enabled, totp_secret FROM authors WHERE email = ?", (ADMIN_EMAIL,)).fetchone()
    assert row["totp_enabled"] == 1 and row["totp_secret"] == secret
    fresh = app.test_client()
    assert "2fa-verify" in login(fresh).headers["Location"]
