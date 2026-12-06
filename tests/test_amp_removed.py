import pytest


@pytest.mark.parametrize("lang", ["en", "fr"])
def test_old_post_amp_url_redirects_permanently(client, make_post, lang):
    make_post(slug="hello", language=lang)
    resp = client.get(f"/{lang}/post/hello/amp")
    assert resp.status_code == 301
    assert resp.headers["Location"].endswith(f"/{lang}/post/hello")


def test_old_page_amp_url_redirects_permanently(client, make_page):
    make_page(slug="about", language="en")
    resp = client.get("/en/page/about/amp")
    assert resp.status_code == 301
    assert resp.headers["Location"].endswith("/en/page/about")


def test_redirect_target_works(client, make_post):
    make_post(slug="hello")
    assert client.get("/en/post/hello/amp", follow_redirects=True).status_code == 200


def test_amp_redirect_does_not_invent_posts(client):
    resp = client.get("/en/post/nope/amp", follow_redirects=True)
    assert resp.status_code == 404


def test_pages_no_longer_advertise_an_amp_version(client, make_post, make_page):
    make_post(slug="hello")
    make_page(slug="about")
    for url in ("/en/post/hello", "/en/page/about"):
        html = client.get(url).get_data(as_text=True)
        assert 'rel="amphtml"' not in html
        assert 'rel="canonical"' in html
