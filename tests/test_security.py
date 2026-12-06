import json
import time

import pytest

from core import _host_in, _safe_redirect, app as flask_app, canonical_lang, clean_comment_content


@pytest.mark.parametrize("target,expected", [
    ("/admin/posts", "/admin/posts"),
    ("/admin/posts?page=2#top", "/admin/posts?page=2#top"),
    ("http://localhost/admin", "/admin"),
    ("https://evil.example/phish", "/fallback"),
    ("//evil.example", "/fallback"),
    ("/\\evil.example", "/fallback"),
    ("\\\\evil.example", "/fallback"),
    ("javascript:alert(1)", "/fallback"),
    ("/ok\r\nSet-Cookie: x=1", "/fallback"),
    ("", "/fallback"),
    (None, "/fallback"),
])
def test_safe_redirect(target, expected):
    with flask_app.test_request_context("/", base_url="http://localhost/"):
        resp = _safe_redirect(target, "/fallback")
    assert resp.headers["Location"] == expected


@pytest.mark.parametrize("referrer,domains,expected", [
    ("https://x.com/status/1", ("x.com",), True),
    ("https://mobile.x.com/a", ("x.com",), True),
    ("https://www.netflix.com/title", ("x.com",), False),
    ("https://www.microsoft.com", ("t.co",), False),
    ("https://t.co/abc", ("x.com", "t.co"), True),
    ("https://evil.example/?u=bing.com", ("bing.com",), False),
    ("https://notbing.com", ("bing.com",), False),
    ("https://www.bing.com/search", ("bing.com",), True),
    ("direct", ("bing.com",), False),
])
def test_host_in(referrer, domains, expected):
    assert _host_in(referrer, *domains) is expected


def test_clean_comment_strips_tags_and_stays_fast():
    assert clean_comment_content("hi <b>there</b>") == "hi there"
    start = time.perf_counter()
    clean_comment_content("<" * 50000)
    assert time.perf_counter() - start < 1.0


@pytest.mark.parametrize("value,expected", [("fr", "fr"), ("xx", "en"), ("fr; evil=1", "en"), (None, "en")])
def test_canonical_lang(value, expected):
    assert canonical_lang(value) == expected


def test_set_language_cookie_and_redirect(client):
    resp = client.get("/set-language/de")
    assert resp.status_code == 302
    assert resp.headers["Location"].endswith("/de")
    assert "preferred_language=de" in resp.headers["Set-Cookie"]
    resp = client.get("/set-language/evil;x=1")
    assert "preferred_language=en" in resp.headers["Set-Cookie"]


def test_media_delete_cannot_escape_uploads(admin_client, tmp_path):
    victim = tmp_path / "victim.txt"
    victim.write_text("keep me")
    admin_client.post("/admin/media/delete/..%2F..%2Fetc%2Fpasswd")
    admin_client.post(f"/admin/media/delete/{victim}")
    assert victim.read_text() == "keep me"


def test_api_errors_do_not_leak_exception_text(admin_client):
    resp = admin_client.post("/admin/api/import-database", data={"file": (__import__("io").BytesIO(b'{"tables": {"posts": {"rows": [{"nope": 1}]}}}'), "b.json")})
    body = json.loads(resp.data)
    assert body["success"] is False
    assert resp.status_code in (400, 500)

    resp = admin_client.post("/admin/api/autosave", data="not json", content_type="application/json")
    assert b"Traceback" not in resp.data and b"File \"" not in resp.data


def test_import_with_hostile_identifiers_is_rejected(admin_client):
    import io
    payload = {"tables": {'posts"; DROP TABLE posts;--': {"rows": [{"id": 1}]}}}
    resp = admin_client.post("/admin/api/import-database",
                             data={"file": (io.BytesIO(json.dumps(payload).encode()), "b.json")})
    assert resp.status_code == 400
    payload = {"tables": {"posts": {"rows": [{'title") VALUES (1); DROP TABLE posts;--': "x"}]}}}
    resp = admin_client.post("/admin/api/import-database",
                             data={"file": (io.BytesIO(json.dumps(payload).encode()), "b.json")})
    assert resp.status_code == 400
