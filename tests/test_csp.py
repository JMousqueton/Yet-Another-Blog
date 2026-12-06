import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent

ADMIN_PAGES = [
    "/admin/dashboard", "/admin/posts", "/admin/posts/new", "/admin/pages", "/admin/pages/new",
    "/admin/media", "/admin/authors", "/admin/authors/new", "/admin/comments",
    "/admin/contact-messages", "/admin/settings", "/admin/statistics", "/admin/about",
]
PUBLIC_PAGES = ["/en", "/en/post/hello", "/en/contact", "/admin/login"]

SCRIPT_TAG = re.compile(r"<script\b([^>]*)>", re.I)


def script_src(response):
    csp = response.headers["Content-Security-Policy"]
    return next(d for d in csp.split(";") if d.strip().startswith("script-src")).strip()


def inline_script_tags(html):
    """Attribute strings of every executable inline <script> (no src, not a data block)."""
    return [a for a in SCRIPT_TAG.findall(html)
            if "src=" not in a and "application/ld+json" not in a]


class TestHeader:
    @pytest.mark.parametrize("path", PUBLIC_PAGES)
    def test_no_unsafe_inline_for_scripts(self, client, make_post, path):
        make_post()
        resp = client.get(path)
        assert resp.status_code == 200, path
        assert "'unsafe-inline'" not in script_src(resp)
        assert "'unsafe-eval'" not in script_src(resp)

    def test_nonce_differs_per_request(self, client):
        a = script_src(client.get("/en/contact"))
        b = script_src(client.get("/en/contact"))
        assert "nonce-" in a and a != b

    def test_hardening_directives_present(self, client):
        csp = client.get("/en").headers["Content-Security-Policy"]
        for directive in ("object-src 'none'", "base-uri 'self'", "form-action 'self'", "frame-ancestors 'none'"):
            assert directive in csp


class TestRenderedPages:
    @pytest.mark.parametrize("path", ADMIN_PAGES)
    def test_admin_inline_scripts_carry_the_header_nonce(self, admin_client, path):
        resp = admin_client.get(path)
        assert resp.status_code == 200, path
        self._check(resp)

    @pytest.mark.parametrize("path", PUBLIC_PAGES)
    def test_public_inline_scripts_carry_the_header_nonce(self, client, make_post, path):
        make_post()
        resp = client.get(path)
        assert resp.status_code == 200, path
        self._check(resp)

    @staticmethod
    def _check(resp):
        html = resp.get_data(as_text=True)
        tags = inline_script_tags(html)
        if tags:
            nonce = re.search(r"'nonce-([^']+)'", script_src(resp)).group(1)
            for attrs in tags:
                assert f'nonce="{nonce}"' in attrs, attrs
        assert not re.search(r"""\son[a-z]+\s*=\s*["']""", html), "inline event handler left in page"
        assert "javascript:" not in re.sub(r"startsWith\('javascript:'\)", "", html)


class TestTemplatesSource:
    """Cheap guard so a future template can't reintroduce what the CSP forbids."""

    def templates(self):
        return list((ROOT / "templates").rglob("*.html"))

    def test_no_inline_event_handlers(self):
        bad = [f"{p.relative_to(ROOT)}:{i}" for p in self.templates()
               for i, line in enumerate(p.read_text().splitlines(), 1)
               if re.search(r"""\son(click|change|submit|load|error|input|keyup|keydown|focus|blur)\s*=""", line)]
        assert not bad, bad

    def test_every_inline_script_has_a_nonce(self):
        bad = []
        for p in self.templates():
            for i, line in enumerate(p.read_text().splitlines(), 1):
                for attrs in SCRIPT_TAG.findall(line):
                    if "src=" in attrs or "application/ld+json" in attrs:
                        continue
                    if "csp_nonce()" not in attrs:
                        bad.append(f"{p.relative_to(ROOT)}:{i}")
        assert not bad, bad


class TestDelegatedActions:
    def test_titles_are_json_escaped_in_data_args(self, admin_client, make_post):
        """The old onclick="deletePost(1, '{{ title }}')" broke out of its string on a quote."""
        make_post(title="x'); alert(1);//")
        html = admin_client.get("/admin/posts").get_data(as_text=True)
        assert "x'); alert" not in html
        assert "x\\u0027); alert" in html

    def test_helper_is_served_and_loaded(self, client, admin_client):
        assert client.get("/static/js/ui-actions.js").status_code == 200
        assert "js/ui-actions.js" in admin_client.get("/admin/dashboard").get_data(as_text=True)
        assert "js/ui-actions.js" in client.get("/en/contact").get_data(as_text=True)

    @pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
    def test_helper_is_valid_javascript(self):
        subprocess.run(["node", "--check", str(ROOT / "static/js/ui-actions.js")], check=True)


class TestTrackingCode:
    """The analytics snippet is admin-supplied HTML; the browser check caught it being blocked."""

    SNIPPET = ('<script>var _p=1;</script>\n'
               '<script async src="https://stats.mousqueton.io/t.js"></script>\n'
               '<script nonce="keepme">var _q=2;</script>')

    def test_inline_tracking_script_gets_the_nonce(self, client, db):
        db.execute("INSERT OR REPLACE INTO settings (key, value) VALUES ('analytics_code', ?)", (self.SNIPPET,))
        db.commit()
        resp = client.get("/en/contact")
        html = resp.get_data(as_text=True)
        nonce = re.search(r"'nonce-([^']+)'", script_src(resp)).group(1)
        assert f'<script nonce="{nonce}">var _p=1;' in html
        assert f'<script nonce="{nonce}" async src="https://stats.mousqueton.io/t.js">' in html
        assert '<script nonce="keepme">' in html  # an existing nonce is left alone
        for attrs in inline_script_tags(html):
            assert 'nonce="' in attrs
