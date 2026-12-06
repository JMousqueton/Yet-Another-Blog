import json
import sqlite3
import sys
from pathlib import Path

import pytest

import database
import init_db

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import export_db  # noqa: E402
import import_db  # noqa: E402


@pytest.fixture
def fresh_db(tmp_path, monkeypatch):
    def _make(name):
        path = tmp_path / name
        monkeypatch.setenv("DATABASE_PATH", str(path))
        init_db.init_database()
        # Mirror the FTS setup app.py performs at startup.
        conn = database.connect(str(path))
        conn.executescript("""
            CREATE VIRTUAL TABLE IF NOT EXISTS posts_fts USING fts5(
                title, content, excerpt, content='posts', content_rowid='id');
            CREATE TRIGGER IF NOT EXISTS posts_fts_ai AFTER INSERT ON posts BEGIN
                INSERT INTO posts_fts(rowid, title, content, excerpt)
                VALUES (new.id, new.title, new.content, new.excerpt); END;
            CREATE TRIGGER IF NOT EXISTS posts_fts_ad AFTER DELETE ON posts BEGIN
                INSERT INTO posts_fts(posts_fts, rowid, title, content, excerpt)
                VALUES ('delete', old.id, old.title, old.content, old.excerpt); END;
        """)
        conn.commit()
        conn.close()
        return path
    return _make


def _search(path, term):
    conn = sqlite3.connect(path)
    try:
        return conn.execute("SELECT COUNT(*) FROM posts_fts WHERE posts_fts MATCH ?", (term,)).fetchone()[0]
    finally:
        conn.close()


def test_connect_uses_wal_and_busy_timeout(tmp_path):
    conn = database.connect(str(tmp_path / "x.db"))
    assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    assert conn.execute("PRAGMA busy_timeout").fetchone()[0] == database.BUSY_TIMEOUT_MS
    conn.close()


def test_migrations_apply_once_and_are_recorded(fresh_db):
    path = fresh_db("m.db")  # init_database already ran migrations
    assert database.run_migrations(str(path)) == []
    conn = sqlite3.connect(path)
    assert "time_spent" in {r[1] for r in conn.execute("PRAGMA table_info(post_views)")}
    assert conn.execute("SELECT MAX(version) FROM schema_version").fetchone()[0] == database.MIGRATIONS[-1][0]


def test_derived_tables_cover_fts_and_shadow_tables(fresh_db):
    conn = sqlite3.connect(fresh_db("d.db"))
    names = database.derived_tables(conn)
    assert {"posts_fts", "posts_fts_data", "posts_fts_idx", "schema_version"} <= names
    assert "posts" not in names


def test_export_import_round_trip_keeps_search_working(fresh_db, tmp_path, monkeypatch):
    src = fresh_db("src.db")
    conn = sqlite3.connect(src)
    conn.execute("INSERT INTO posts (title, slug, content, language, status, publish_date) "
                 "VALUES ('Zeppelin', 'z', 'airship content', 'en', 'published', '2020-01-01')")
    conn.commit()
    conn.close()

    backup = tmp_path / "backup.json"
    assert export_db.export_database(src, backup)
    tables = json.loads(backup.read_text())["tables"]
    assert "posts" in tables
    assert not any(t.startswith("posts_fts") or t == "schema_version" for t in tables)

    dst = fresh_db("dst.db")
    monkeypatch.setattr("builtins.input", lambda *_: "y")
    assert import_db.import_database(dst, str(backup), force_wipe=True)

    c = sqlite3.connect(dst)
    assert c.execute("SELECT COUNT(*) FROM posts WHERE slug='z'").fetchone()[0] == 1
    assert c.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    c.close()
    assert _search(dst, "zeppelin") == 1


def test_import_production_style_backup(fresh_db, tmp_path, monkeypatch):
    """Old backups carry FTS internals and columns the target may not know about."""
    dst = fresh_db("prod.db")
    backup = tmp_path / "prod.json"
    backup.write_text(json.dumps({"export_date": "2026-12-06", "tables": {
        "posts": {"rows": [{
            "id": 1, "title": "Old", "slug": "old", "content": "legacy words", "language": "en",
            "status": "published", "publish_date": "2020-01-01", "column_from_the_future": 1}]},
        "posts_fts_data": {"rows": [{"id": 1, "block": "garbage"}]},
        "posts_fts": {"rows": [{"title": "garbage"}]},
        "post_views": {"rows": [{"post_id": 1, "post_slug": "old", "language": "en", "time_spent": 0}]},
    }}))
    monkeypatch.setattr("builtins.input", lambda *_: "y")
    assert import_db.import_database(dst, str(backup), force_wipe=True)
    c = sqlite3.connect(dst)
    assert c.execute("SELECT COUNT(*) FROM posts").fetchone()[0] == 1
    assert c.execute("SELECT COUNT(*) FROM post_views").fetchone()[0] == 1
    c.close()
    assert _search(dst, "legacy") == 1


def test_admin_api_backup_round_trip(admin_client, make_post, db):
    """The admin UI export/import must not touch FTS internals and must keep search working."""
    make_post(title="Dirigible", slug="dirigible", content="lighter than air")
    resp = admin_client.get("/admin/api/export-database")
    assert resp.status_code == 200
    data = json.loads(resp.data)
    assert "posts" in data["tables"]
    assert not any(t.startswith("posts_fts") or t == "schema_version" for t in data["tables"])

    # An older backup that still carries FTS internals must import cleanly.
    data["tables"]["posts_fts_data"] = {"rows": [{"id": 1, "block": "garbage"}]}
    import io
    resp = admin_client.post("/admin/api/import-database", data={
        "erase": "true", "file": (io.BytesIO(json.dumps(data).encode()), "b.json")})
    assert resp.status_code == 200, resp.data
    assert json.loads(resp.data)["success"] is True
    assert db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    assert db.execute("SELECT COUNT(*) FROM posts_fts WHERE posts_fts MATCH 'dirigible'").fetchone()[0] == 1
