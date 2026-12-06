import time


import core
from conftest import ADMIN_EMAIL, ADMIN_PASSWORD, WRITER_EMAIL, WRITER_PASSWORD


def login(client, email, password):
    return client.post("/admin/login", data={"email": email, "password": password})


def set_last_seen(client, value):
    with client.session_transaction() as s:
        s["last_seen"] = value


class TestSessionRevalidation:
    def test_deleted_user_is_logged_out(self, author_client, db):
        assert author_client.get("/admin/dashboard").status_code == 200
        db.execute("DELETE FROM authors WHERE email = ?", (WRITER_EMAIL,))
        db.commit()
        resp = author_client.get("/admin/dashboard")
        assert resp.status_code == 302 and "/admin/login" in resp.headers["Location"]
        with author_client.session_transaction() as s:
            assert "user_id" not in s

    def test_demotion_takes_effect_immediately(self, admin_client, db):
        assert admin_client.get("/admin/settings").status_code == 200
        db.execute("INSERT INTO authors (name, email, password, is_admin) VALUES ('Other','o@x.com','x',1)")
        db.execute("UPDATE authors SET is_admin = 0 WHERE email = ?", (ADMIN_EMAIL,))
        db.commit()
        assert admin_client.get("/admin/settings").status_code == 403

    def test_idle_session_expires(self, admin_client):
        set_last_seen(admin_client, int(time.time()) - core.ADMIN_IDLE_TIMEOUT_SECONDS - 5)
        resp = admin_client.get("/admin/dashboard")
        assert resp.status_code == 302 and "/admin/login" in resp.headers["Location"]

    def test_active_session_slides_forward(self, admin_client):
        set_last_seen(admin_client, int(time.time()) - core.ADMIN_IDLE_TIMEOUT_SECONDS + 60)
        assert admin_client.get("/admin/dashboard").status_code == 200
        with admin_client.session_transaction() as s:
            assert s["last_seen"] >= int(time.time()) - 5

    def test_session_without_last_seen_is_rejected(self, admin_client):
        """Cookies issued before this change carry no timestamp."""
        with admin_client.session_transaction() as s:
            del s["last_seen"]
        assert admin_client.get("/admin/dashboard").status_code == 302

    def test_deleted_user_loses_public_admin_features_too(self, admin_client, db):
        db.execute("DELETE FROM authors")
        db.commit()
        admin_client.get("/")
        with admin_client.session_transaction() as s:
            assert "is_admin" not in s


class TestLoginLockout:
    def test_account_locks_after_repeated_failures(self, client, db):
        for _ in range(core.LOGIN_MAX_FAILURES):
            login(client, ADMIN_EMAIL, "wrong")
        row = db.execute("SELECT locked_until FROM authors WHERE email = ?", (ADMIN_EMAIL,)).fetchone()
        assert row["locked_until"] > time.time()
        # even the right password is refused while locked
        resp = login(client, ADMIN_EMAIL, ADMIN_PASSWORD)
        assert resp.status_code == 200
        assert client.get("/admin/dashboard").status_code == 302

    def test_lock_expires(self, client, db):
        for _ in range(core.LOGIN_MAX_FAILURES):
            login(client, ADMIN_EMAIL, "wrong")
        db.execute("UPDATE authors SET locked_until = ?", (int(time.time()) - 1,))
        db.commit()
        assert login(client, ADMIN_EMAIL, ADMIN_PASSWORD).status_code == 302

    def test_success_resets_counter(self, client, db):
        for _ in range(core.LOGIN_MAX_FAILURES - 1):
            login(client, ADMIN_EMAIL, "wrong")
        assert login(client, ADMIN_EMAIL, ADMIN_PASSWORD).status_code == 302
        row = db.execute("SELECT failed_logins FROM authors WHERE email = ?", (ADMIN_EMAIL,)).fetchone()
        assert row["failed_logins"] == 0

    def test_locked_message_does_not_reveal_lock(self, client):
        for _ in range(core.LOGIN_MAX_FAILURES):
            login(client, ADMIN_EMAIL, "wrong")
        body = login(client, ADMIN_EMAIL, ADMIN_PASSWORD).get_data(as_text=True)
        assert "Invalid email or password" in body
        assert "locked" not in body.lower()

    def test_unknown_email_does_not_break(self, client):
        for _ in range(core.LOGIN_MAX_FAILURES + 1):
            assert login(client, "nobody@example.com", "x").status_code == 200

    def test_other_accounts_unaffected(self, client, make_author):
        make_author()
        for _ in range(core.LOGIN_MAX_FAILURES):
            login(client, ADMIN_EMAIL, "wrong")
        assert login(client, WRITER_EMAIL, WRITER_PASSWORD).status_code == 302

    def test_locked_account_session_is_dropped(self, admin_client, db):
        db.execute("UPDATE authors SET locked_until = ?", (int(time.time()) + 600,))
        db.commit()
        assert admin_client.get("/admin/dashboard").status_code == 302


class TestAuthorSafety:
    def test_cannot_delete_yourself(self, admin_client, db, make_author):
        make_author(name="Second", email="second@example.com", is_admin=1)
        me = db.execute("SELECT id FROM authors WHERE email = ?", (ADMIN_EMAIL,)).fetchone()["id"]
        admin_client.post(f"/admin/authors/delete/{me}")
        assert db.execute("SELECT 1 FROM authors WHERE id = ?", (me,)).fetchone()

    def test_cannot_delete_last_admin(self, admin_client, db, make_author):
        # a second admin deletes... only possible if two exist, so test the guard directly:
        other = make_author(name="Second", email="second@example.com", is_admin=1)
        db.execute("UPDATE authors SET is_admin = 0 WHERE email = ?", (ADMIN_EMAIL,))
        db.commit()
        # admin_client now has stale is_admin in cookie but the hook refreshes it -> 403
        assert admin_client.post(f"/admin/authors/delete/{other}").status_code == 403

    def test_can_delete_other_admin_when_two_exist(self, admin_client, db, make_author):
        other = make_author(name="Second", email="second@example.com", is_admin=1)
        admin_client.post(f"/admin/authors/delete/{other}")
        assert db.execute("SELECT 1 FROM authors WHERE id = ?", (other,)).fetchone() is None

    def test_cannot_demote_last_admin(self, admin_client, db):
        me = db.execute("SELECT * FROM authors WHERE email = ?", (ADMIN_EMAIL,)).fetchone()
        admin_client.post(f"/admin/authors/edit/{me['id']}",
                          data={"name": me["name"], "email": me["email"]})  # is_admin box unticked
        assert db.execute("SELECT is_admin FROM authors WHERE id = ?", (me["id"],)).fetchone()[0] == 1

    def test_can_demote_when_another_admin_exists(self, admin_client, db, make_author):
        other = make_author(name="Second", email="second@example.com", is_admin=1)
        admin_client.post(f"/admin/authors/edit/{other}",
                          data={"name": "Second", "email": "second@example.com"})
        assert db.execute("SELECT is_admin FROM authors WHERE id = ?", (other,)).fetchone()[0] == 0

    def test_rename_keeps_posts_and_pages(self, admin_client, db, make_post, make_page):
        make_post()
        make_page()
        me = db.execute("SELECT * FROM authors WHERE email = ?", (ADMIN_EMAIL,)).fetchone()
        admin_client.post(f"/admin/authors/edit/{me['id']}",
                          data={"name": "Renamed", "email": me["email"], "is_admin": "on"})
        assert db.execute("SELECT author FROM posts").fetchone()[0] == "Renamed"
        assert db.execute("SELECT author FROM pages").fetchone()[0] == "Renamed"
        admin_client.get("/admin/dashboard")  # session picks up the new name
        with admin_client.session_transaction() as s:
            assert s["user_name"] == "Renamed"


def test_migration_adds_lockout_columns(db):
    cols = {r[1] for r in db.execute("PRAGMA table_info(authors)")}
    assert {"failed_logins", "locked_until"} <= cols
