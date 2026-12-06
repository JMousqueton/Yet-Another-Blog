from werkzeug.security import check_password_hash

from conftest import WRITER_EMAIL, WRITER_PASSWORD


def author(db, name):
    return db.execute("SELECT * FROM authors WHERE name = ?", (name,)).fetchone()


def author_form(**over):
    data = {"name": "Newbie", "email": "newbie@example.com", "password": "a long enough password"}
    data.update(over)
    return data


class TestAuthors:
    def test_admin_creates_author_with_hashed_password(self, admin_client, db):
        assert admin_client.post("/admin/authors/new", data=author_form()).status_code == 302
        row = author(db, "Newbie")
        assert row["password"] != "a long enough password"
        assert check_password_hash(row["password"], "a long enough password")
        assert row["is_admin"] == 0

    def test_short_password_rejected(self, admin_client, db):
        admin_client.post("/admin/authors/new", data=author_form(password="short"))
        assert author(db, "Newbie") is None

    def test_duplicate_name_or_email_rejected(self, admin_client, db):
        admin_client.post("/admin/authors/new", data=author_form(name="Admin"))
        admin_client.post("/admin/authors/new", data=author_form(email="admin@example.com"))
        assert db.execute("SELECT COUNT(*) FROM authors").fetchone()[0] == 1

    def test_new_author_can_log_in(self, admin_client, app):
        admin_client.post("/admin/authors/new", data=author_form())
        fresh = app.test_client()
        resp = fresh.post("/admin/login", data={"email": "newbie@example.com", "password": "a long enough password"})
        assert resp.status_code == 302 and fresh.get("/admin").status_code == 200

    def test_author_cannot_promote_themselves(self, author_client, db):
        wid = author(db, "Writer")["id"]
        resp = author_client.post(f"/admin/authors/edit/{wid}", data={
            "name": "Writer", "email": WRITER_EMAIL, "is_admin": "on"})
        assert resp.status_code == 302
        assert author(db, "Writer")["is_admin"] == 0
        assert author_client.get("/admin/settings").status_code == 403

    def test_author_cannot_edit_another_author(self, author_client, db):
        admin_id = author(db, "Admin")["id"]
        assert author_client.get(f"/admin/authors/edit/{admin_id}").status_code == 403
        author_client.post(f"/admin/authors/edit/{admin_id}", data={"name": "Pwned", "email": "p@example.com"})
        assert author(db, "Pwned") is None

    def test_author_can_change_own_password(self, author_client, app, db):
        wid = author(db, "Writer")["id"]
        author_client.post(f"/admin/authors/edit/{wid}", data={
            "name": "Writer", "email": WRITER_EMAIL, "password": "brand new long password"})
        assert check_password_hash(author(db, "Writer")["password"], "brand new long password")
        assert not check_password_hash(author(db, "Writer")["password"], WRITER_PASSWORD)

    def test_cannot_delete_author_who_has_posts(self, admin_client, make_post, db):
        make_post(slug="x")
        admin_client.post(f"/admin/authors/delete/{author(db, 'Admin')['id']}")
        assert author(db, "Admin") is not None

    def test_delete_author_without_posts(self, admin_client, make_author, db):
        wid = make_author()
        admin_client.post(f"/admin/authors/delete/{wid}")
        assert author(db, "Writer") is None


class TestSettings:
    def test_settings_roundtrip(self, admin_client, client, db):
        resp = admin_client.post("/admin/settings", data={
            "blog_title_en": "Brand New Title", "enable_comments": "on", "enabled_lang_en": "on",
            "enabled_lang_fr": "on", "enabled_lang_de": "on", "items_per_page": "5", "template_css": "dark.css"})
        assert resp.status_code in (200, 302)
        value = lambda k: (db.execute("SELECT value FROM settings WHERE key = ?", (k,)).fetchone() or [None])[0]
        assert value("blog_title_en") == "Brand New Title"
        assert value("enable_comments") == "on"
        assert b"Brand New Title" in client.get("/en").data

    def test_disabling_a_language_hides_it(self, admin_client, client):
        admin_client.post("/admin/settings", data={"enabled_lang_en": "on", "enabled_lang_fr": "on"})
        assert client.get("/de").status_code == 404
        assert client.get("/fr").status_code == 200

    def test_settings_form_renders(self, admin_client):
        assert admin_client.get("/admin/settings").status_code == 200
