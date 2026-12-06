import time

import pytest

URL = "/en/post/talk/comment"


@pytest.fixture(autouse=True)
def comments_on(db, make_post):
    db.execute("INSERT OR REPLACE INTO settings (key, value) VALUES ('enable_comments', 'on')")
    make_post(title="Talk", slug="talk")
    db.execute("UPDATE posts SET enable_comments = 1 WHERE slug = 'talk'")
    db.commit()


def _count(db):
    return db.execute("SELECT COUNT(*) FROM comments").fetchone()[0]


def _arm(client, age=10, answer=5):
    """Simulate having loaded the form `age` seconds ago with captcha answer `answer`."""
    with client.session_transaction() as s:
        s["comment_captcha_answer"] = answer
        s["comment_form_ts"] = time.time() - age


def _post(client, **over):
    data = {"author_name": "Alice", "content": "Nice article!", "captcha_answer": "5"}
    data.update(over)
    return client.post(URL, data=data)


def test_valid_comment_is_stored_pending(client, db):
    _arm(client)
    assert _post(client).status_code == 302
    row = db.execute("SELECT status FROM comments").fetchone()
    assert row["status"] == "pending"


def test_honeypot_silently_drops(client, db):
    _arm(client)
    assert _post(client, website="http://spam.example").status_code == 302
    assert _count(db) == 0


def test_too_fast_submission_rejected(client, db):
    _arm(client, age=0.1)
    _post(client)
    assert _count(db) == 0


def test_missing_timestamp_rejected(client, db):
    with client.session_transaction() as s:
        s["comment_captcha_answer"] = 5
    _post(client)
    assert _count(db) == 0


def test_stale_form_rejected(client, db):
    _arm(client, age=25 * 3600)
    _post(client)
    assert _count(db) == 0


def test_too_many_links_rejected(client, db):
    _arm(client)
    _post(client, content="buy http://a.example and http://b.example")
    assert _count(db) == 0


def test_single_link_allowed(client, db):
    _arm(client)
    _post(client, content="see https://example.com for details")
    assert _count(db) == 1


def test_wrong_captcha_rejected(client, db):
    _arm(client)
    _post(client, captcha_answer="9")
    assert _count(db) == 0


def test_captcha_cannot_be_replayed(client, db):
    _arm(client)
    _post(client, content="first")
    # Same session, no new form load: the solved captcha must not work again.
    _post(client, content="second")
    assert _count(db) == 1
