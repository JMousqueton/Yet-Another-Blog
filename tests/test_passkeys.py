import time

import core
from conftest import ADMIN_EMAIL, ADMIN_PASSWORD
from softkey import UP, SoftKey


def register(client, key=None, name="Laptop", **create_kwargs):
    """Run the full registration ceremony; returns (key, verify_response)."""
    key = key or SoftKey()
    options = client.post("/admin/passkeys/register/options").get_json()
    resp = client.post("/admin/passkeys/register/verify",
                       json={"name": name, "credential": key.create(options, **create_kwargs)})
    return key, resp


def sign_in(client, key, **get_kwargs):
    options = client.post("/admin/passkey/login/options").get_json()
    return client.post("/admin/passkey/login/verify", json={"credential": key.get(options, **get_kwargs)})


def admin_id(db):
    return db.execute("SELECT id FROM authors WHERE email = ?", (ADMIN_EMAIL,)).fetchone()["id"]


def logged_in(client):
    return client.get("/admin/dashboard").status_code == 200


class TestRegistration:
    def test_options_demand_a_discoverable_user_verified_credential(self, admin_client):
        opts = admin_client.post("/admin/passkeys/register/options").get_json()
        assert opts["rp"]["id"] == "localhost"
        assert opts["authenticatorSelection"]["residentKey"] == "required"
        assert opts["authenticatorSelection"]["userVerification"] == "required"
        assert opts["user"]["name"] == ADMIN_EMAIL

    def test_register_stores_the_credential(self, admin_client, db):
        key, resp = register(admin_client, name="MacBook")
        assert resp.status_code == 200
        row = db.execute("SELECT * FROM passkeys").fetchone()
        assert row["credential_id"] == key.id and row["name"] == "MacBook"
        assert row["author_id"] == admin_id(db)

    def test_requires_user_verification(self, admin_client, db):
        _, resp = register(admin_client, flags=UP)  # no UV flag
        assert resp.status_code == 400
        assert db.execute("SELECT COUNT(*) FROM passkeys").fetchone()[0] == 0

    def test_wrong_origin_rejected(self, admin_client, db):
        _, resp = register(admin_client, origin="https://evil.example")
        assert resp.status_code == 400
        assert db.execute("SELECT COUNT(*) FROM passkeys").fetchone()[0] == 0

    def test_challenge_is_single_use(self, admin_client, db):
        key = SoftKey()
        options = admin_client.post("/admin/passkeys/register/options").get_json()
        cred = key.create(options)
        assert admin_client.post("/admin/passkeys/register/verify", json={"credential": cred}).status_code == 200
        assert admin_client.post("/admin/passkeys/register/verify", json={"credential": cred}).status_code == 400

    def test_verify_without_options_is_rejected(self, admin_client):
        cred = SoftKey().create({"challenge": "AAAA"})
        assert admin_client.post("/admin/passkeys/register/verify", json={"credential": cred}).status_code == 400

    def test_expired_challenge_rejected(self, admin_client):
        key = SoftKey()
        options = admin_client.post("/admin/passkeys/register/options").get_json()
        with admin_client.session_transaction() as s:
            s["webauthn_reg"] = {**s["webauthn_reg"], "t": int(time.time()) - 3600}
        resp = admin_client.post("/admin/passkeys/register/verify", json={"credential": key.create(options)})
        assert resp.status_code == 400

    def test_same_authenticator_cannot_be_added_twice(self, admin_client, db):
        key, _ = register(admin_client)
        _, resp = register(admin_client, key=key)
        assert resp.status_code == 400
        assert db.execute("SELECT COUNT(*) FROM passkeys").fetchone()[0] == 1

    def test_existing_credentials_are_excluded_from_new_options(self, admin_client):
        key, _ = register(admin_client)
        opts = admin_client.post("/admin/passkeys/register/options").get_json()
        assert [c["id"] for c in opts["excludeCredentials"]] == [key.id]

    def test_limit_per_user(self, admin_client):
        for _ in range(10):
            assert register(admin_client)[1].status_code == 200
        assert admin_client.post("/admin/passkeys/register/options").status_code == 400

    def test_garbage_payload_is_a_400_not_a_500(self, admin_client):
        admin_client.post("/admin/passkeys/register/options")
        assert admin_client.post("/admin/passkeys/register/verify", json={"credential": {"id": 1}}).status_code == 400
        assert admin_client.post("/admin/passkeys/register/verify", data="not json").status_code == 400


class TestSignIn:
    def setup_key(self, admin_client, client_factory):
        key, _ = register(admin_client)
        return key, client_factory()

    def test_passkey_signs_in_without_password(self, admin_client, app, db):
        key, _ = register(admin_client)
        fresh = app.test_client()
        assert not logged_in(fresh)
        resp = sign_in(fresh, key)
        assert resp.status_code == 200 and resp.get_json()["redirect"].endswith("/admin/dashboard")
        assert logged_in(fresh)
        row = db.execute("SELECT * FROM passkeys").fetchone()
        assert row["sign_count"] == 1 and row["last_used_at"] is not None

    def test_skips_totp_because_it_counts_as_both_factors(self, admin_client, app, db):
        key, _ = register(admin_client)
        db.execute("UPDATE authors SET totp_enabled = 1, totp_secret = 'JBSWY3DPEHPK3PXP'")
        db.commit()
        fresh = app.test_client()
        assert sign_in(fresh, key).status_code == 200
        assert logged_in(fresh)

    def test_options_ask_for_user_verification(self, client):
        opts = client.post("/admin/passkey/login/options").get_json()
        assert opts["userVerification"] == "required" and opts["rpId"] == "localhost"

    def test_unknown_credential_rejected(self, client):
        assert sign_in(client, SoftKey()).status_code == 400
        assert not logged_in(client)

    def test_bad_signature_rejected(self, admin_client, app):
        key, _ = register(admin_client)
        fresh = app.test_client()
        assert sign_in(fresh, key, tamper=True).status_code == 400
        assert not logged_in(fresh)

    def test_missing_user_verification_rejected(self, admin_client, app):
        key, _ = register(admin_client)
        fresh = app.test_client()
        assert sign_in(fresh, key, flags=UP).status_code == 400
        assert not logged_in(fresh)

    def test_wrong_origin_rejected(self, admin_client, app):
        key, _ = register(admin_client)
        fresh = app.test_client()
        assert sign_in(fresh, key, origin="https://evil.example").status_code == 400

    def test_assertion_cannot_be_replayed(self, admin_client, app):
        key, _ = register(admin_client)
        fresh = app.test_client()
        options = fresh.post("/admin/passkey/login/options").get_json()
        cred = key.get(options)
        assert fresh.post("/admin/passkey/login/verify", json={"credential": cred}).status_code == 200
        other = app.test_client()
        assert other.post("/admin/passkey/login/verify", json={"credential": cred}).status_code == 400

    def test_counter_rollback_rejected(self, admin_client, app):
        key, _ = register(admin_client)
        assert sign_in(app.test_client(), key).status_code == 200  # count 1
        assert sign_in(app.test_client(), key).status_code == 200  # count 2
        assert sign_in(app.test_client(), key, sign_count=1).status_code == 400  # cloned authenticator

    def test_locked_account_cannot_use_a_passkey(self, admin_client, app, db):
        key, _ = register(admin_client)
        db.execute("UPDATE authors SET locked_until = ?", (int(time.time()) + 600,))
        db.commit()
        fresh = app.test_client()
        assert sign_in(fresh, key).status_code == 400
        assert not logged_in(fresh)

    def test_successful_passkey_login_clears_failed_attempts(self, admin_client, app, db):
        key, _ = register(admin_client)
        db.execute("UPDATE authors SET failed_logins = 3")
        db.commit()
        sign_in(app.test_client(), key)
        assert db.execute("SELECT failed_logins FROM authors").fetchone()[0] == 0

    def test_challenge_is_single_use(self, admin_client, app):
        key, _ = register(admin_client)
        fresh = app.test_client()
        options = fresh.post("/admin/passkey/login/options").get_json()
        fresh.post("/admin/passkey/login/verify", json={"credential": key.get(options, tamper=True)})
        # the failed attempt consumed the challenge; a correct answer to it no longer works
        assert fresh.post("/admin/passkey/login/verify", json={"credential": key.get(options)}).status_code == 400

    def test_passkey_of_a_deleted_user_is_useless(self, admin_client, app, db):
        key, _ = register(admin_client)
        db.execute("DELETE FROM authors")
        db.commit()
        assert sign_in(app.test_client(), key).status_code == 400

    def test_garbage_is_a_400(self, client):
        client.post("/admin/passkey/login/options")
        assert client.post("/admin/passkey/login/verify", json={"credential": "x"}).status_code == 400
        assert client.post("/admin/passkey/login/verify", data="nope").status_code == 400


class TestManagement:
    def test_page_lists_passkeys_and_login_offers_the_button(self, admin_client, client):
        register(admin_client, name="Work laptop")
        assert "Work laptop" in admin_client.get("/admin/2fa/setup").get_data(as_text=True)
        assert "Sign in with a passkey" in client.get("/admin/login").get_data(as_text=True)

    def test_remove_own_passkey(self, admin_client, db):
        register(admin_client)
        pk = db.execute("SELECT id FROM passkeys").fetchone()["id"]
        assert admin_client.post(f"/admin/passkeys/{pk}/delete").status_code == 302
        assert db.execute("SELECT COUNT(*) FROM passkeys").fetchone()[0] == 0

    def test_cannot_remove_someone_elses_passkey(self, admin_client, make_author, app, db):
        register(admin_client)
        pk = db.execute("SELECT id FROM passkeys").fetchone()["id"]
        make_author()
        from conftest import WRITER_EMAIL, WRITER_PASSWORD
        other = app.test_client()
        other.post("/admin/login", data={"email": WRITER_EMAIL, "password": WRITER_PASSWORD})
        assert other.post(f"/admin/passkeys/{pk}/delete").status_code == 404
        assert db.execute("SELECT COUNT(*) FROM passkeys").fetchone()[0] == 1

    def test_deleting_an_author_removes_their_passkeys(self, admin_client, make_author, app, db):
        from conftest import WRITER_EMAIL, WRITER_PASSWORD
        writer = make_author()
        wc = app.test_client()
        wc.post("/admin/login", data={"email": WRITER_EMAIL, "password": WRITER_PASSWORD})
        register(wc)
        assert db.execute("SELECT COUNT(*) FROM passkeys WHERE author_id = ?", (writer,)).fetchone()[0] == 1
        admin_client.post(f"/admin/authors/delete/{writer}")
        assert db.execute("SELECT COUNT(*) FROM passkeys").fetchone()[0] == 0

    def test_passwordless_login_still_works_alongside(self, client):
        assert client.post("/admin/login", data={"email": ADMIN_EMAIL, "password": ADMIN_PASSWORD}).status_code == 302

    def test_migration_created_the_table(self, db):
        cols = {r[1] for r in db.execute("PRAGMA table_info(passkeys)")}
        assert {"author_id", "credential_id", "public_key", "sign_count", "name"} <= cols

    def test_rp_id_and_origin_can_be_pinned(self, app, client):
        app.config["WEBAUTHN_RP_ID"] = "blog.example.com"
        app.config["WEBAUTHN_ORIGIN"] = "https://blog.example.com"
        try:
            assert client.post("/admin/passkey/login/options").get_json()["rpId"] == "blog.example.com"
        finally:
            app.config["WEBAUTHN_RP_ID"] = ""
            app.config["WEBAUTHN_ORIGIN"] = ""
            assert core.app.config["WEBAUTHN_RP_ID"] == ""
