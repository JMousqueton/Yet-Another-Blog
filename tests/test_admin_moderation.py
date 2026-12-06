"""Comment moderation and the contact inbox."""
import pytest


@pytest.fixture
def commented_post(db, make_post):
    make_post(title="Talk", slug="talk")
    pid = db.execute("SELECT id FROM posts WHERE slug = 'talk'").fetchone()["id"]
    db.execute("UPDATE posts SET enable_comments = 1 WHERE id = ?", (pid,))
    db.execute("INSERT OR REPLACE INTO settings (key, value) VALUES ('enable_comments', 'on')")
    db.commit()
    return pid


@pytest.fixture
def comments(db, commented_post):
    ids = []
    for name, text in (("Ann", "zebra-alpha"), ("Bob", "zebra-beta"), ("Cy", "zebra-gamma")):
        cur = db.execute(
            "INSERT INTO comments (post_id, author_name, content, status, language) VALUES (?, ?, ?, 'pending', 'en')",
            (commented_post, name, text),
        )
        ids.append(cur.lastrowid)
    db.commit()
    return ids


def status(db, cid):
    row = db.execute("SELECT status FROM comments WHERE id = ?", (cid,)).fetchone()
    return row["status"] if row else None


class TestComments:
    def test_pending_comments_are_hidden_until_approved(self, admin_client, client, comments, db):
        assert b"zebra-alpha" not in client.get("/en/post/talk").data
        admin_client.post(f"/admin/comments/{comments[0]}/approve")
        assert status(db, comments[0]) == "approved"
        assert b"zebra-alpha" in client.get("/en/post/talk").data

    def test_moderation_list(self, admin_client, comments):
        page = admin_client.get("/admin/comments")
        assert page.status_code == 200 and b"Ann" in page.data

    def test_delete_comment(self, admin_client, comments, db):
        admin_client.post(f"/admin/comments/{comments[1]}/delete")
        assert status(db, comments[1]) is None

    def test_bulk_approve_and_delete(self, admin_client, comments, db):
        admin_client.post("/admin/comments/bulk-action",
                          data={"action": "approve", "comment_ids": [comments[0], comments[1]]})
        assert status(db, comments[0]) == status(db, comments[1]) == "approved"
        assert status(db, comments[2]) == "pending"
        admin_client.post("/admin/comments/bulk-action", data={"action": "delete", "comment_ids": [comments[0]]})
        assert status(db, comments[0]) is None

    def test_bulk_with_nothing_selected_or_bad_action_changes_nothing(self, admin_client, comments, db):
        admin_client.post("/admin/comments/bulk-action", data={"action": "delete"})
        admin_client.post("/admin/comments/bulk-action", data={"action": "explode", "comment_ids": comments})
        assert [status(db, c) for c in comments] == ["pending"] * 3

    def test_bulk_ids_are_parameterised(self, admin_client, comments, db):
        admin_client.post("/admin/comments/bulk-action",
                          data={"action": "delete", "comment_ids": ["0) OR (1=1", comments[0]]})
        assert status(db, comments[1]) == "pending"

    def test_bulk_redirect_stays_on_site(self, admin_client, comments):
        resp = admin_client.post("/admin/comments/bulk-action", data={"action": "approve", "comment_ids": comments},
                                 headers={"Referer": "https://evil.example/x"})
        assert "evil.example" not in resp.headers["Location"]


class TestContactInbox:
    @pytest.fixture
    def message(self, db):
        cur = db.execute("INSERT INTO contact_messages (name, email, subject, message, language) "
                         "VALUES ('Zed', 'zed@example.com', 'Hello', 'Is anyone there?', 'en')")
        db.commit()
        return cur.lastrowid

    def test_viewing_marks_read_and_unread_reverts(self, admin_client, message, db):
        def is_read():
            return db.execute("SELECT is_read FROM contact_messages WHERE id = ?", (message,)).fetchone()[0]
        assert not is_read()
        assert b"Is anyone there?" in admin_client.get(f"/admin/contact-messages/{message}").data
        assert is_read()
        admin_client.post(f"/admin/contact-messages/{message}/mark-unread")
        assert not is_read()

    def test_delete_message(self, admin_client, message, db):
        admin_client.post(f"/admin/contact-messages/{message}/delete")
        assert db.execute("SELECT COUNT(*) FROM contact_messages").fetchone()[0] == 0

    def test_inbox_lists_messages(self, admin_client, message):
        assert b"Zed" in admin_client.get("/admin/contact-messages").data

    def test_unknown_message_redirects(self, admin_client):
        assert admin_client.get("/admin/contact-messages/999").status_code == 302
