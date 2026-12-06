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


@pytest.fixture(autouse=True)
def clean_db():
    """Empty content tables and seed one admin before every test."""
    conn = sqlite3.connect(os.environ["DATABASE_PATH"])
    for table in ("comments", "posts", "pages", "contact_messages", "post_views", "authors"):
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
