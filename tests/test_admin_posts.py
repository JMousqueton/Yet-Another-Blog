import json

import pytest


def form(**over):
    data = {
        "title": "My First Post", "slug": "", "content": "Hello **world**", "excerpt": "short",
        "language": "en", "status": "published", "publish_date": "2020-01-01T00:00",
        "author": "Admin",
    }
    data.update(over)
    return data


def row(db, slug, language="en"):
    return db.execute("SELECT * FROM posts WHERE slug = ? AND language = ?", (slug, language)).fetchone()


class TestCreate:
    def test_admin_creates_post_and_it_goes_public(self, admin_client, client, db):
        resp = admin_client.post("/admin/posts/new", data=form())
        assert resp.status_code == 302
        post = row(db, "my-first-post")
        assert post["title"] == "My First Post" and post["status"] == "published"
        assert b"My First Post" in client.get("/en").data

    def test_slug_is_normalised(self, admin_client, db):
        admin_client.post("/admin/posts/new", data=form(slug="Crème Brûlée & Co!"))
        assert row(db, "creme-brulee-co") is not None

    def test_missing_required_fields_creates_nothing(self, admin_client, db):
        resp = admin_client.post("/admin/posts/new", data=form(content=""))
        assert resp.status_code == 200
        assert db.execute("SELECT COUNT(*) FROM posts").fetchone()[0] == 0

    def test_author_is_forced_to_their_own_name(self, author_client, db):
        author_client.post("/admin/posts/new", data=form(author="Admin"))
        assert row(db, "my-first-post")["author"] == "Writer"

    def test_author_cannot_take_over_someone_elses_slug(self, author_client, make_post, db):
        make_post(title="Admins post", slug="my-first-post")
        resp = author_client.post("/admin/posts/new", data=form(title="Hijack", slug="my-first-post", content="mine"))
        assert resp.status_code == 200
        post = row(db, "my-first-post")
        assert post["title"] == "Admins post" and post["author"] == "Admin"

    def test_scheduled_post_is_not_public_yet(self, admin_client, client, db):
        admin_client.post("/admin/posts/new", data=form(status="scheduled", publish_date="2999-01-01T00:00"))
        assert client.get("/en/post/my-first-post").status_code == 404

    def test_script_in_content_is_not_served(self, admin_client, client):
        admin_client.post("/admin/posts/new", data=form(content="hi <script>alert(1)</script>"))
        body = client.get("/en/post/my-first-post").data
        assert b"<script>alert(1)</script>" not in body


class TestEdit:
    def test_admin_edits_post(self, admin_client, make_post, post_id, db):
        make_post(title="Old", slug="old")
        pid = post_id("old")
        assert admin_client.get(f"/admin/posts/edit/{pid}").status_code == 200
        resp = admin_client.post(f"/admin/posts/edit/{pid}", data=form(title="New title", slug="old"))
        assert resp.status_code == 302
        assert row(db, "old")["title"] == "New title"

    def test_author_cannot_edit_someone_elses_post(self, author_client, make_post, post_id, db):
        make_post(title="Admins", slug="admins")
        pid = post_id("admins")
        resp = author_client.post(f"/admin/posts/edit/{pid}", data=form(title="Defaced", slug="admins"))
        assert resp.status_code in (302, 403)
        assert row(db, "admins")["title"] == "Admins"

    def test_author_can_edit_own_post(self, author_client, make_post, post_id, db):
        make_post(title="Mine", slug="mine")
        db.execute("UPDATE posts SET author = 'Writer' WHERE slug = 'mine'")
        db.commit()
        pid = post_id("mine")
        author_client.post(f"/admin/posts/edit/{pid}", data=form(title="Mine v2", slug="mine"))
        assert row(db, "mine")["title"] == "Mine v2"


class TestDeleteAndPublish:
    def test_admin_deletes_post(self, admin_client, make_post, post_id, db):
        make_post(slug="gone")
        resp = admin_client.post(f"/admin/posts/delete/{post_id('gone')}")
        assert resp.status_code == 302
        assert row(db, "gone") is None

    def test_author_cannot_delete_someone_elses_post(self, author_client, make_post, post_id, db):
        make_post(slug="keep")
        assert author_client.post(f"/admin/posts/delete/{post_id('keep')}").status_code == 403
        assert row(db, "keep") is not None

    def test_delete_requires_post_method(self, admin_client, make_post, post_id):
        make_post(slug="safe")
        assert admin_client.get(f"/admin/posts/delete/{post_id('safe')}").status_code == 405

    def test_publish_now(self, admin_client, make_post, post_id, db):
        make_post(slug="soon", status="draft")
        resp = admin_client.post(f"/admin/posts/{post_id('soon')}/publish-now")
        assert json.loads(resp.data)["success"] is True
        assert row(db, "soon")["status"] == "published"

    def test_author_cannot_publish_someone_elses_post(self, author_client, make_post, post_id, db):
        make_post(slug="theirs", status="draft")
        resp = author_client.post(f"/admin/posts/{post_id('theirs')}/publish-now")
        assert resp.status_code == 403
        assert row(db, "theirs")["status"] == "draft"

    def test_publish_unknown_post(self, admin_client):
        assert admin_client.post("/admin/posts/999/publish-now").status_code == 404


class TestShareLinks:
    def test_share_link_previews_a_draft(self, admin_client, client, make_post, post_id):
        make_post(title="Secret draft", slug="secret", status="draft")
        assert client.get("/en/post/secret").status_code == 404
        resp = admin_client.post(f"/admin/posts/{post_id('secret')}/generate-share-link")
        url = json.loads(resp.data)["preview_url"]
        preview = client.get(url[url.index("/preview/"):])
        assert preview.status_code == 200 and b"Secret draft" in preview.data

    def test_unknown_preview_token(self, client):
        assert client.get("/preview/not-a-real-token").status_code == 404

    def test_author_cannot_share_someone_elses_draft(self, author_client, make_post, post_id):
        make_post(slug="theirs", status="draft")
        assert author_client.post(f"/admin/posts/{post_id('theirs')}/generate-share-link").status_code == 403

    def test_regenerating_invalidates_the_old_link(self, admin_client, client, make_post, post_id):
        make_post(slug="d", status="draft")
        pid = post_id("d")
        first = json.loads(admin_client.post(f"/admin/posts/{pid}/generate-share-link").data)["preview_url"]
        admin_client.post(f"/admin/posts/{pid}/generate-share-link")
        assert client.get(first[first.index("/preview/"):]).status_code == 404


class TestListing:
    def test_admin_sees_all_posts_author_sees_own(self, admin_client, author_client, make_post, db):
        make_post(title="By admin", slug="a")
        make_post(title="By writer", slug="w")
        db.execute("UPDATE posts SET author = 'Writer' WHERE slug = 'w'")
        db.commit()
        admin_page = admin_client.get("/admin/posts").data
        assert b"By admin" in admin_page and b"By writer" in admin_page
        author_page = author_client.get("/admin/posts").data
        assert b"By writer" in author_page and b"By admin" not in author_page


@pytest.mark.parametrize("path", ["/admin/posts/edit/999", "/admin/pages/edit/999"])
def test_editing_unknown_item_redirects_back(admin_client, path):
    assert admin_client.get(path).status_code in (302, 404)
