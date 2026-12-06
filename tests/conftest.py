"""Shared fixtures.

app.py reads its configuration from the environment at import time and starts
a scheduler, so the environment is prepared before the module is imported and
the whole session shares one temporary database.
"""
import os
import sqlite3
import sys
import tempfile
from pathlib import Path

import pytest
from werkzeug.security import generate_password_hash

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

_TMP = tempfile.mkdtemp(prefix="blog-tests-")
os.environ["SECRET_KEY"] = "test-secret-key-not-for-production"
os.environ["DATABASE_PATH"] = os.path.join(_TMP, "test.db")
os.environ["DEBUG"] = "False"

import init_db  # noqa: E402

init_db.init_database()

import app as blog  # noqa: E402

blog.app.config.update(TESTING=True, WTF_CSRF_ENABLED=False, SESSION_COOKIE_SECURE=False)
blog.limiter.enabled = False

ADMIN_EMAIL = "admin@example.com"
ADMIN_PASSWORD = "correct horse battery staple"


def pytest_sessionfinish(session, exitstatus):
    if blog.scheduler.running:
        blog.scheduler.shutdown(wait=False)


def _snapshot_settings():
    conn = sqlite3.connect(os.environ["DATABASE_PATH"])
    try:
        return conn.execute("SELECT * FROM settings").fetchall()
    finally:
        conn.close()


_SETTINGS_BASELINE = _snapshot_settings()


@pytest.fixture(autouse=True)
def clean_db():
    """Empty content tables, restore settings and seed one admin before every test."""
    conn = sqlite3.connect(os.environ["DATABASE_PATH"])
    conn.execute("DELETE FROM settings")
    if _SETTINGS_BASELINE:
        marks = ",".join("?" * len(_SETTINGS_BASELINE[0]))
        conn.executemany(f"INSERT INTO settings VALUES ({marks})", _SETTINGS_BASELINE)
    for table in ("comments", "posts", "pages", "contact_messages", "post_views", "passkeys", "authors"):
        try:
            conn.execute(f"DELETE FROM {table}")
        except sqlite3.OperationalError:
            pass
    conn.execute(
        "INSERT INTO authors (name, email, password, is_admin) VALUES (?, ?, ?, 1)",
        ("Admin", ADMIN_EMAIL, generate_password_hash(ADMIN_PASSWORD)),
    )
    conn.commit()
    conn.close()
    yield


@pytest.fixture
def app():
    return blog.app


@pytest.fixture
def client(app):
    return app.test_client()


@pytest.fixture
def db():
    conn = sqlite3.connect(os.environ["DATABASE_PATH"])
    conn.row_factory = sqlite3.Row
    yield conn
    conn.close()


@pytest.fixture
def make_post(db):
    def _make(title="Hello", slug="hello", language="en", status="published",
              content="Some **content**", publish_date="2020-01-01T00:00:00", **extra):
        db.execute(
            "INSERT INTO posts (title, slug, content, language, status, publish_date, author) "
            "VALUES (?, ?, ?, ?, ?, ?, 'Admin')",
            (title, slug, content, language, status, publish_date),
        )
        db.commit()
        return slug
    return _make


@pytest.fixture
def admin_client(client):
    resp = client.post("/admin/login", data={"email": ADMIN_EMAIL, "password": ADMIN_PASSWORD})
    assert resp.status_code == 302
    return client


WRITER_EMAIL = "writer@example.com"
WRITER_PASSWORD = "writer password 123"


@pytest.fixture
def make_author(db):
    """Insert an author row and return its id."""
    def _make(name="Writer", email=WRITER_EMAIL, password=WRITER_PASSWORD, is_admin=0):
        cur = db.execute(
            "INSERT INTO authors (name, email, password, is_admin) VALUES (?, ?, ?, ?)",
            (name, email, generate_password_hash(password), is_admin),
        )
        db.commit()
        return cur.lastrowid
    return _make


@pytest.fixture
def author_client(app, make_author):
    """A logged-in, non-admin author named 'Writer'."""
    make_author()
    client = app.test_client()
    resp = client.post("/admin/login", data={"email": WRITER_EMAIL, "password": WRITER_PASSWORD})
    assert resp.status_code == 302
    return client


@pytest.fixture
def make_page(db):
    def _make(title="About", slug="about", language="en", status="published",
              content="Page body", publish_date="2020-01-01T00:00:00", author="Admin"):
        cur = db.execute(
            "INSERT INTO pages (title, slug, content, language, status, publish_date, author) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (title, slug, content, language, status, publish_date, author),
        )
        db.commit()
        return cur.lastrowid
    return _make


@pytest.fixture
def post_id(db):
    """Look up a post id by slug."""
    def _id(slug, language="en"):
        row = db.execute("SELECT id FROM posts WHERE slug = ? AND language = ?", (slug, language)).fetchone()
        return row["id"] if row else None
    return _id
