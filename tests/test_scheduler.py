from app import update_scheduled_posts


def _status(db, slug):
    return db.execute("SELECT status FROM posts WHERE slug = ?", (slug,)).fetchone()["status"]


def test_due_scheduled_post_gets_published(db, make_post, monkeypatch):
    monkeypatch.setattr("app.send_email", lambda *a, **k: None, raising=False)
    make_post(slug="due", status="scheduled", publish_date="2000-01-01T00:00:00")
    update_scheduled_posts()
    assert _status(db, "due") == "published"


def test_future_scheduled_post_stays_scheduled(db, make_post, monkeypatch):
    monkeypatch.setattr("app.send_email", lambda *a, **k: None, raising=False)
    make_post(slug="later", status="scheduled", publish_date="2999-01-01T00:00:00")
    update_scheduled_posts()
    assert _status(db, "later") == "scheduled"


def test_drafts_are_untouched(db, make_post, monkeypatch):
    monkeypatch.setattr("app.send_email", lambda *a, **k: None, raising=False)
    make_post(slug="draft", status="draft", publish_date="2000-01-01T00:00:00")
    update_scheduled_posts()
    assert _status(db, "draft") == "draft"
