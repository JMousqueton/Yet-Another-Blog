import io
import os

import pytest
from PIL import Image


@pytest.fixture(autouse=True)
def isolated_uploads(tmp_path, monkeypatch):
    """The admin writes to relative static/uploads; keep test files out of the real one."""
    (tmp_path / "static" / "uploads").mkdir(parents=True)
    (tmp_path / "static" / "authors").mkdir(parents=True)
    monkeypatch.chdir(tmp_path)
    return tmp_path / "static" / "uploads"


def png(size=(40, 30)):
    buf = io.BytesIO()
    Image.new("RGB", size, "red").save(buf, "PNG")
    buf.seek(0)
    return buf


def upload(client, fileobj, name):
    return client.post("/admin/media", data={"media_file": (fileobj, name)}, content_type="multipart/form-data")


def stored(folder):
    return sorted(p.name for p in folder.iterdir())


def test_image_upload_is_saved(admin_client, isolated_uploads):
    assert upload(admin_client, png(), "photo.png").status_code == 302
    files = stored(isolated_uploads)
    assert len(files) == 1 and files[0].startswith("media_")
    assert Image.open(isolated_uploads / files[0]).size == (40, 30)


def test_large_images_are_downscaled(admin_client, isolated_uploads):
    upload(admin_client, png((3000, 1000)), "big.png")
    (name,) = stored(isolated_uploads)
    assert Image.open(isolated_uploads / name).width <= 1200


def test_fake_image_is_rejected(admin_client, isolated_uploads):
    upload(admin_client, io.BytesIO(b"<?php system($_GET['c']); ?>"), "shell.png")
    assert stored(isolated_uploads) == []


def test_fake_pdf_is_rejected(admin_client, isolated_uploads):
    upload(admin_client, io.BytesIO(b"not really a pdf"), "doc.pdf")
    assert stored(isolated_uploads) == []


def test_disallowed_extension_is_rejected(admin_client, isolated_uploads):
    upload(admin_client, io.BytesIO(b"echo hi"), "run.sh")
    upload(admin_client, io.BytesIO(b"<html></html>"), "page.html")
    assert stored(isolated_uploads) == []


def test_filename_without_extension_does_not_crash(admin_client, isolated_uploads):
    resp = upload(admin_client, io.BytesIO(b"data"), "README")
    assert resp.status_code in (200, 302)
    assert stored(isolated_uploads) == []


def test_path_traversal_filename_stays_in_uploads(admin_client, isolated_uploads, tmp_path):
    upload(admin_client, png(), "../../escape.png")
    assert not (tmp_path / "escape.png").exists()
    assert not os.path.exists(tmp_path.parent / "escape.png")


def test_delete_uploaded_file(admin_client, isolated_uploads):
    upload(admin_client, png(), "photo.png")
    (name,) = stored(isolated_uploads)
    admin_client.post(f"/admin/media/delete/{name}")
    assert stored(isolated_uploads) == []


def test_media_page_lists_uploads(admin_client, isolated_uploads):
    upload(admin_client, png(), "photo.png")
    (name,) = stored(isolated_uploads)
    assert name.encode() in admin_client.get("/admin/media").data


def test_featured_image_on_post_is_converted_to_webp(admin_client, isolated_uploads, db):
    admin_client.post("/admin/posts/new", content_type="multipart/form-data", data={
        "title": "With image", "content": "x", "language": "en", "status": "published",
        "publish_date": "2020-01-01T00:00", "author": "Admin", "featured_image": (png(), "cover.png")})
    image = db.execute("SELECT featured_image FROM posts WHERE slug = 'with-image'").fetchone()["featured_image"]
    assert image and image.endswith(".webp")
