"""Every /admin route must reject anonymous users, and admin-only routes must reject authors."""
import pytest

import core  # noqa: F401  (registers the app and routes)
from conftest import ADMIN_EMAIL, ADMIN_PASSWORD

# Routes any logged-in author may use. Everything else under /admin needs is_admin.
AUTHOR_ALLOWED = {
    "admin_dashboard", "admin_posts", "admin_pages", "admin_new_post", "admin_edit_post",
    "admin_new_page", "admin_edit_page", "admin_delete_post", "admin_delete_page",
    "admin_generate_share_link", "admin_generate_page_share_link", "admin_publish_now",
    "admin_publish_page_now", "admin_authors", "admin_edit_author", "admin_statistics",
    "api_post_stats", "api_autosave", "admin_about", "admin_logout", "admin_2fa_setup",
    # public by design: the login screens themselves
    "admin_login", "admin_2fa_verify", "passkey_login_options", "passkey_login_verify",
    # passkey management belongs to the logged-in author themselves
    "passkey_register_options", "passkey_register_verify", "passkey_delete",
}
PUBLIC_ADMIN = {"admin_login", "admin_2fa_verify", "passkey_login_options", "passkey_login_verify"}


def _admin_rules(app):
    seen = set()
    for rule in app.url_map.iter_rules():
        if rule.rule.startswith("/admin") and rule.endpoint not in seen:
            seen.add(rule.endpoint)
            yield rule


def _url(rule):
    url = rule.rule
    for part in ("<int:post_id>", "<int:page_id>", "<int:author_id>", "<int:message_id>",
                 "<int:comment_id>", "<int:passkey_id>"):
        url = url.replace(part, "999999")
    return url.replace("<filename>", "nothing.webp")


def _call(client, rule):
    method = "POST" if "POST" in rule.methods and "GET" not in rule.methods else "GET"
    return client.open(_url(rule), method=method)


def test_there_are_admin_routes_to_check(app):
    assert len(list(_admin_rules(app))) > 30


def test_anonymous_users_are_sent_to_login(app, client):
    for rule in _admin_rules(app):
        if rule.endpoint in PUBLIC_ADMIN:
            continue
        resp = _call(client, rule)
        assert resp.status_code == 302 and "/admin/login" in resp.headers["Location"], rule.endpoint


def test_authors_cannot_reach_admin_only_routes(app, author_client):
    checked = 0
    for rule in _admin_rules(app):
        if rule.endpoint in AUTHOR_ALLOWED:
            continue
        resp = _call(author_client, rule)
        assert resp.status_code == 403, f"{rule.endpoint} returned {resp.status_code} for a non-admin"
        checked += 1
    assert checked >= 15


def test_admin_can_reach_read_only_admin_pages(admin_client):
    for url in ("/admin", "/admin/posts", "/admin/pages", "/admin/comments", "/admin/contact-messages",
                "/admin/authors", "/admin/settings", "/admin/media", "/admin/statistics", "/admin/about",
                "/admin/posts/new", "/admin/pages/new", "/admin/authors/new"):
        assert admin_client.get(url).status_code == 200, url


def test_session_is_cleared_on_logout(admin_client):
    assert admin_client.get("/admin").status_code == 200
    admin_client.post("/admin/logout")
    assert admin_client.get("/admin").status_code == 302


@pytest.mark.parametrize("target", ["https://evil.example/", "//evil.example", "/\\evil.example"])
def test_login_does_not_redirect_off_site(client, target):
    resp = client.post("/admin/login?next=" + target, data={"email": ADMIN_EMAIL, "password": ADMIN_PASSWORD})
    assert resp.status_code == 302
    assert "evil.example" not in resp.headers["Location"]
