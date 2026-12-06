import json


def form(**over):
    data = {
        "title": "About us", "slug": "", "content": "All about us", "language": "en",
        "status": "published", "publish_date": "2020-01-01T00:00", "author": "Admin",
    }
    data.update(over)
    return data


def page(db, slug, language="en"):
    return db.execute("SELECT * FROM pages WHERE slug = ? AND language = ?", (slug, language)).fetchone()


def page_id(db, slug):
    return page(db, slug)["id"]


def test_create_page_and_view_it(admin_client, client, db):
    resp = admin_client.post("/admin/pages/new", data=form())
    assert resp.status_code == 302
    assert page(db, "about-us")["title"] == "About us"
    public = client.get("/en/page/about-us")
    assert public.status_code == 200 and b"All about us" in public.data
    assert client.get("/en/page/about-us/amp").status_code == 301  # AMP was removed; old URLs redirect


def test_missing_fields_create_nothing(admin_client, db):
    admin_client.post("/admin/pages/new", data=form(title=""))
    assert db.execute("SELECT COUNT(*) FROM pages").fetchone()[0] == 0


def test_draft_page_is_not_public(admin_client, client):
    admin_client.post("/admin/pages/new", data=form(status="draft"))
    assert client.get("/en/page/about-us").status_code == 404


def test_edit_page(admin_client, make_page, db):
    make_page(slug="about", title="Old")
    pid = page_id(db, "about")
    assert admin_client.get(f"/admin/pages/edit/{pid}").status_code == 200
    admin_client.post(f"/admin/pages/edit/{pid}", data=form(title="New", slug="about"))
    assert page(db, "about")["title"] == "New"


def test_delete_page(admin_client, make_page, db):
    make_page(slug="bye")
    assert admin_client.post(f"/admin/pages/delete/{page_id(db, 'bye')}").status_code == 302
    assert page(db, "bye") is None


def test_author_cannot_delete_or_publish_someone_elses_page(author_client, make_page, db):
    make_page(slug="theirs", status="draft")
    pid = page_id(db, "theirs")
    assert author_client.post(f"/admin/pages/delete/{pid}").status_code == 403
    assert author_client.post(f"/admin/pages/{pid}/publish-now").status_code == 403
    assert author_client.post(f"/admin/pages/{pid}/generate-share-link").status_code == 403
    row = page(db, "theirs")
    assert row is not None and row["status"] == "draft"


def test_publish_now_and_share_link(admin_client, client, make_page, db):
    make_page(slug="soon", status="draft", title="Soon")
    pid = page_id(db, "soon")
    url = json.loads(admin_client.post(f"/admin/pages/{pid}/generate-share-link").data)["preview_url"]
    assert client.get(url[url.index("/preview/"):]).status_code == 200
    assert json.loads(admin_client.post(f"/admin/pages/{pid}/publish-now").data)["success"] is True
    assert page(db, "soon")["status"] == "published"
