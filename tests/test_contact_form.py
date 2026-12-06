"""Public contact form."""
import pytest


class TestContactForm:
    def test_captcha_shown_to_the_visitor_is_the_one_checked(self, app, db):
        """Regression: the POST used to regenerate the captcha before checking it (accepted ~1 in 7)."""
        accepted = 0
        for _ in range(15):
            visitor = app.test_client()
            visitor.get("/en/contact")
            with visitor.session_transaction() as s:
                answer = s["captcha_answer"]
            resp = visitor.post("/en/contact", data={
                "name": "V", "email": "v@example.com", "message": "m",
                "captcha_answer": str(answer), "promotional_check": "YES"})
            accepted += resp.status_code == 302
        assert accepted == 15

    def test_captcha_is_single_use(self, client, db):
        client.get("/en/contact")
        with client.session_transaction() as s:
            answer = s["captcha_answer"]
        data = {"name": "V", "email": "v@example.com", "message": "m",
                "captcha_answer": str(answer), "promotional_check": "YES"}
        assert client.post("/en/contact", data=data).status_code == 302
        assert client.post("/en/contact", data=data).status_code == 200
        assert db.execute("SELECT COUNT(*) FROM contact_messages").fetchone()[0] == 1

    def _submit(self, client, **over):
        with client.session_transaction() as s:
            s["captcha_answer"] = 7
        data = {"name": "Visitor", "email": "v@example.com", "subject": "Hi", "message": "Nice blog",
                "captcha_answer": "7", "promotional_check": "YES"}
        data.update(over)
        return client.post("/en/contact", data=data)

    def test_valid_message_is_stored(self, client, db):
        assert self._submit(client).status_code == 302
        assert db.execute("SELECT name FROM contact_messages").fetchone()["name"] == "Visitor"

    @pytest.mark.parametrize("over", [{"captcha_answer": "1"}, {"promotional_check": "no"}, {"message": ""}])
    def test_invalid_submissions_are_rejected(self, client, db, over):
        assert self._submit(client, **over).status_code == 200
        assert db.execute("SELECT COUNT(*) FROM contact_messages").fetchone()[0] == 0

    def test_html_in_message_is_escaped_in_the_inbox(self, client, admin_client, db):
        self._submit(client, message="<script>alert(1)</script>")
        mid = db.execute("SELECT id FROM contact_messages").fetchone()["id"]
        assert b"<script>alert(1)</script>" not in admin_client.get(f"/admin/contact-messages/{mid}").data
