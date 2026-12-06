import gzip
import json
import sqlite3
import sys
import tarfile
from datetime import datetime, timedelta
from pathlib import Path

import pytest

import database
import init_db

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import backup_db  # noqa: E402


@pytest.fixture
def blog(tmp_path, monkeypatch):
    """A WAL-mode database with one post whose data is still only in the -wal file."""
    db_path = tmp_path / "blog.db"
    monkeypatch.setenv("DATABASE_PATH", str(db_path))
    init_db.init_database()
    conn = database.connect(str(db_path))
    conn.execute("PRAGMA wal_autocheckpoint = 0")
    conn.execute("INSERT INTO posts (title, slug, content, language, status, publish_date) "
                 "VALUES ('Only in WAL', 'wal-post', 'x', 'en', 'published', '2020-01-01')")
    conn.commit()
    (tmp_path / "static" / "uploads").mkdir(parents=True)
    (tmp_path / "static" / "uploads" / "photo.webp").write_bytes(b"webp-bytes")
    (tmp_path / "static" / "uploads" / ".gitkeep").write_text("")
    (tmp_path / "static" / "authors").mkdir(parents=True)
    (tmp_path / "static" / "authors" / "me.webp").write_bytes(b"avatar")
    yield db_path
    conn.close()


def restore(gz_path, target):
    with gzip.open(gz_path, "rb") as fin, open(target, "wb") as fout:
        fout.write(fin.read())
    return sqlite3.connect(target)


def test_snapshot_includes_data_still_in_the_wal(blog, tmp_path):
    result = backup_db.run_backup(blog, tmp_path / "out")
    assert result["posts"] >= 1
    restored = restore(tmp_path / "out" / result["created"][0], tmp_path / "restored.db")
    assert restored.execute("SELECT title FROM posts WHERE slug = 'wal-post'").fetchone()[0] == "Only in WAL"
    assert restored.execute("PRAGMA integrity_check").fetchone()[0] == "ok"


def test_a_plain_file_copy_would_have_missed_that_row(blog, tmp_path):
    """Why the online backup API is used instead of cp."""
    copy = tmp_path / "naive.db"
    copy.write_bytes(blog.read_bytes())
    naive = sqlite3.connect(copy)
    assert naive.execute("SELECT COUNT(*) FROM posts WHERE slug = 'wal-post'").fetchone()[0] == 0


def test_media_is_archived_without_placeholders(blog, tmp_path):
    result = backup_db.run_backup(blog, tmp_path / "out")
    archive = tmp_path / "out" / next(n for n in result["created"] if n.startswith("uploads-"))
    with tarfile.open(archive) as tar:
        names = sorted(tar.getnames())
    assert names == ["static/authors/me.webp", "static/uploads/photo.webp"]
    assert result["media_files"] == 2


def test_missing_media_directories_are_fine(blog, tmp_path):
    result = backup_db.run_backup(blog, tmp_path / "out", media_dirs=("no/such/dir",))
    assert result["media_files"] == 0


def test_optional_json_export_skips_derived_tables(blog, tmp_path):
    result = backup_db.run_backup(blog, tmp_path / "out", with_json=True)
    name = next(n for n in result["created"] if n.endswith(".json.gz"))
    with gzip.open(tmp_path / "out" / name, "rt", encoding="utf-8") as fh:
        payload = json.load(fh)
    assert "posts" in payload["tables"]
    assert not any(t.startswith("posts_fts") or t == "schema_version" for t in payload["tables"])


def test_retention_keeps_only_the_newest(blog, tmp_path):
    start = datetime(2026, 1, 1, 3, 30)
    for day in range(5):
        backup_db.run_backup(blog, tmp_path / "out", keep=3, now=start + timedelta(days=day))
    out = tmp_path / "out"
    assert [p.name for p in sorted(out.glob("blog-*.db.gz"))] == [
        f"blog-2026010{d}-033000.db.gz" for d in (3, 4, 5)]
    assert len(list(out.glob("uploads-*.tar.gz"))) == 3


def test_missing_database_is_an_error(tmp_path, capsys):
    assert backup_db.main(["--database", str(tmp_path / "nope.db"), "--dest", str(tmp_path / "out")]) == 1
    assert "BACKUP FAILED" in capsys.readouterr().err


def test_corrupt_database_is_an_error_and_leaves_no_backup(tmp_path, capsys):
    bad = tmp_path / "blog.db"
    bad.write_bytes(b"this is not a sqlite database" * 100)
    assert backup_db.main(["--database", str(bad), "--dest", str(tmp_path / "out")]) == 1
    assert not list((tmp_path / "out").glob("blog-*.db.gz"))


def test_main_reports_success(blog, tmp_path, capsys):
    assert backup_db.main(["--database", str(blog), "--dest", str(tmp_path / "out")]) == 0
    assert "backup ok" in capsys.readouterr().out


def test_failed_offsite_copy_keeps_local_backup_and_exits_2(blog, tmp_path, monkeypatch, capsys):
    class Failed:
        returncode = 23
        stderr = "ssh: connect to host backup refused"

    monkeypatch.setattr(backup_db.subprocess, "run", lambda *a, **k: Failed())
    code = backup_db.main(["--database", str(blog), "--dest", str(tmp_path / "out"), "--rsync", "backup@host:/srv/"])
    assert code == 2
    assert list((tmp_path / "out").glob("blog-*.db.gz"))
    assert "OFF-SITE COPY FAILED" in capsys.readouterr().err
