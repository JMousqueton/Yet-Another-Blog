import json
from datetime import datetime, timedelta


def autosave(client, **data):
    return client.post("/admin/api/autosave", data=json.dumps(data), content_type="application/json")


def post_row(db, slug="draft-1", language="en"):
    return db.execute("SELECT * FROM posts WHERE slug = ? AND language = ?", (slug, language)).fetchone()


class TestAutosave:
    def test_creates_a_draft(self, admin_client, db):
        body = json.loads(autosave(admin_client, title="WIP", content="text", slug="draft-1").data)
        assert body["success"] is True
        row = post_row(db)
        assert row["status"] == "draft" and row["id"] == body["post_id"]

    def test_draft_is_never_public(self, admin_client, client):
        autosave(admin_client, title="WIP", content="text", slug="draft-1")
        assert client.get("/en/post/draft-1").status_code == 404

    def test_updates_existing_post(self, admin_client, make_post, post_id, db):
        make_post(slug="draft-1", status="draft")
        pid = post_id("draft-1")
        autosave(admin_client, post_id=pid, title="Renamed", content="new", slug="draft-1")
        assert post_row(db)["title"] == "Renamed"

    def test_empty_payload_is_rejected(self, admin_client, db):
        assert autosave(admin_client, title="", content="").status_code == 400
        assert admin_client.post("/admin/api/autosave", data="not json", content_type="application/json").status_code in (400, 415, 500)
        assert db.execute("SELECT COUNT(*) FROM posts").fetchone()[0] == 0

    def test_missing_slug_gets_a_default(self, admin_client, db):
        autosave(admin_client, title="No slug", content="x")
        assert db.execute("SELECT slug FROM posts").fetchone()["slug"].startswith("untitled-")

    def test_unknown_post_id(self, admin_client):
        assert autosave(admin_client, post_id=424242, title="x", content="y").status_code == 404

    def test_author_cannot_overwrite_someone_elses_post(self, author_client, make_post, post_id, db):
        make_post(title="Admins", slug="draft-1", status="draft")
        resp = autosave(author_client, post_id=post_id("draft-1"), title="Defaced", content="x", slug="draft-1")
        assert resp.status_code == 403
        assert post_row(db)["title"] == "Admins"

    def test_author_cannot_hijack_someone_elses_draft_by_reusing_its_slug(self, author_client, make_post, db):
        """Creating a 'new' draft with an existing draft's slug must not rewrite that draft."""
        make_post(title="Admins draft", slug="draft-1", status="draft", content="private notes")
        autosave(author_client, title="Mine", content="overwritten", slug="draft-1")
        row = post_row(db)
        assert row["title"] == "Admins draft" and row["content"] == "private notes"

    def test_author_cannot_attribute_a_post_to_someone_else(self, author_client, db):
        autosave(author_client, title="Sneaky", content="x", slug="draft-1", author="Admin")
        assert post_row(db)["author"] == "Writer"


class TestPurgeViews:
    def test_purge_removes_only_old_views(self, admin_client, make_post, post_id, db):
        make_post(slug="p")
        pid = post_id("p")
        old = (datetime.now() - timedelta(days=45)).isoformat()
        new = datetime.now().isoformat()
        for when in (old, old, new):
            db.execute("INSERT INTO post_views (post_id, post_slug, language, viewed_at) VALUES (?, 'p', 'en', ?)",
                       (pid, when))
        db.commit()
        body = json.loads(admin_client.post("/admin/api/purge-old-views").data)
        assert body["success"] is True and body["deleted"] == 2
        assert db.execute("SELECT COUNT(*) FROM post_views").fetchone()[0] == 1


class TestStatistics:
    def test_post_views_are_counted_and_shown(self, admin_client, client, make_post, post_id):
        make_post(slug="popular")
        client.get("/en/post/popular")
        client.get("/en/post/popular")
        stats = json.loads(admin_client.get(f"/admin/api/post-stats/{post_id('popular')}").data)
        assert stats["total_views"] == 2
        assert admin_client.get("/admin/statistics").status_code == 200

    def test_stats_for_unknown_post(self, admin_client):
        assert admin_client.get("/admin/api/post-stats/424242").status_code == 404

    def test_dashboard_counts(self, admin_client, make_post):
        make_post(slug="a")
        make_post(slug="b", status="draft")
        assert admin_client.get("/admin/dashboard").status_code == 200
