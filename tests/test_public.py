import xml.etree.ElementTree as ET


def test_root_redirects_to_a_language(client):
    resp = client.get("/")
    assert resp.status_code == 302


def test_index_renders(client, make_post):
    make_post(title="Visible Post", slug="visible")
    resp = client.get("/en")
    assert resp.status_code == 200
    assert b"Visible Post" in resp.data


def test_post_detail(client, make_post):
    make_post(title="Detail Post", slug="detail")
    resp = client.get("/en/post/detail")
    assert resp.status_code == 200
    assert b"Detail Post" in resp.data


def test_draft_is_not_public(client, make_post):
    make_post(title="Secret", slug="secret", status="draft")
    assert client.get("/en/post/secret").status_code == 404
    assert b"Secret" not in client.get("/en").data


def test_unknown_post_404(client):
    assert client.get("/en/post/does-not-exist").status_code == 404


def test_security_headers(client):
    resp = client.get("/en")
    assert "Content-Security-Policy" in resp.headers


def test_rss_is_valid_xml_and_lists_published_only(client, make_post):
    make_post(title="In Feed", slug="in-feed")
    make_post(title="Not In Feed", slug="not-in-feed", status="draft")
    resp = client.get("/en/rss")
    assert resp.status_code == 200
    ET.fromstring(resp.data)
    assert b"In Feed" in resp.data
    assert b"Not In Feed" not in resp.data


def test_sitemap_is_valid_xml(client, make_post):
    make_post(slug="mapped")
    resp = client.get("/sitemap.xml")
    assert resp.status_code == 200
    ET.fromstring(resp.data)
    assert b"mapped" in resp.data
