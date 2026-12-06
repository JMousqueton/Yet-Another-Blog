#!/usr/bin/env python3
"""
Scheduled backup: consistent database snapshot plus uploaded media.

Usage:
    python scripts/backup_db.py --database blog.db --dest /var/backups/yet-another-blog
    python scripts/backup_db.py --database blog.db --dest backups --keep 30 --rsync backup@host:/srv/blog/

Writes, per run:
    blog-<timestamp>.db.gz       SQLite snapshot (verified with PRAGMA integrity_check)
    uploads-<timestamp>.tar.gz   static/uploads and static/authors (images and PDFs)
    blog-<timestamp>.json.gz     optional portable export (--json)

The snapshot uses SQLite's online backup API, so it is consistent while the app is
running and includes data still sitting in the -wal file (a plain `cp blog.db` does not).
Restore: stop the service, `gunzip -c blog-<ts>.db.gz > blog.db`, delete blog.db-wal and
blog.db-shm, extract the uploads archive in the app directory, start the service.
"""
import argparse
import gzip
import json
import shutil
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from database import derived_tables  # noqa: E402

DEFAULT_MEDIA_DIRS = ("static/uploads", "static/authors")


def snapshot_database(database, out_path):
    """Copy the live database into out_path using the online backup API and verify it."""
    src = sqlite3.connect(f"file:{database}?mode=ro", uri=True)
    dst = sqlite3.connect(out_path)
    try:
        src.backup(dst)
        result = dst.execute("PRAGMA integrity_check").fetchone()[0]
        if result != "ok":
            raise RuntimeError(f"integrity_check failed on the snapshot: {result}")
        posts = dst.execute("SELECT COUNT(*) FROM posts").fetchone()[0]
    finally:
        dst.close()
        src.close()
    return posts


def gzip_file(path, target):
    with open(path, "rb") as fin, gzip.open(target, "wb", compresslevel=6) as fout:
        shutil.copyfileobj(fin, fout)


def archive_media(base_dir, media_dirs, target):
    """Tar the media directories (relative to base_dir). Returns the number of files archived."""
    count = 0
    with tarfile.open(target, "w:gz") as tar:
        for rel in media_dirs:
            folder = Path(base_dir) / rel
            if not folder.is_dir():
                continue
            for item in sorted(folder.rglob("*")):
                if item.is_file() and item.name != ".gitkeep":
                    tar.add(item, arcname=str(item.relative_to(base_dir)))
                    count += 1
    return count


def export_json(database, target):
    """Portable JSON export (same shape as export_db.py, minus derived tables)."""
    conn = sqlite3.connect(f"file:{database}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        skip = derived_tables(conn)
        names = [r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
        tables = {}
        for name in names:
            if name in skip:
                continue
            rows = [dict(r) for r in conn.execute(f'SELECT * FROM "{name}"')]
            tables[name] = {"columns": list(rows[0].keys()) if rows else [], "rows": rows}
    finally:
        conn.close()
    payload = {"metadata": {"export_date": datetime.now().isoformat(), "database": str(database),
                            "tables_count": len(tables)}, "tables": tables}
    with gzip.open(target, "wt", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False, default=str)


def prune(dest, prefix, suffix, keep):
    """Delete all but the newest `keep` backups of one kind. Returns the names removed."""
    files = sorted(Path(dest).glob(f"{prefix}-*{suffix}"))
    stale = files[:-keep] if keep > 0 else []
    for old in stale:
        old.unlink()
    return [p.name for p in stale]


def run_backup(database, dest, media_dirs=DEFAULT_MEDIA_DIRS, keep=14, with_json=False, base_dir=None, now=None):
    database = Path(database)
    if not database.is_file():
        raise FileNotFoundError(f"database not found: {database}")
    base_dir = Path(base_dir) if base_dir else database.resolve().parent
    dest = Path(dest)
    dest.mkdir(parents=True, exist_ok=True)
    stamp = (now or datetime.now()).strftime("%Y%m%d-%H%M%S")
    created = []

    with tempfile.TemporaryDirectory(prefix="blog-backup-") as tmp:
        raw = Path(tmp) / "snapshot.db"
        posts = snapshot_database(database, raw)
        db_out = dest / f"blog-{stamp}.db.gz"
        gzip_file(raw, db_out)
        created.append(db_out)

    media_out = dest / f"uploads-{stamp}.tar.gz"
    media_files = archive_media(base_dir, media_dirs, media_out)
    created.append(media_out)

    if with_json:
        json_out = dest / f"blog-{stamp}.json.gz"
        export_json(database, json_out)
        created.append(json_out)

    removed = []
    for prefix, suffix in (("blog", ".db.gz"), ("uploads", ".tar.gz"), ("blog", ".json.gz")):
        removed += prune(dest, prefix, suffix, keep)
    return {"created": [p.name for p in created], "posts": posts, "media_files": media_files, "removed": removed}


def main(argv=None):
    parser = argparse.ArgumentParser(description="Back up the blog database and uploaded media")
    parser.add_argument("--database", required=True, help="path to the SQLite database")
    parser.add_argument("--dest", required=True, help="directory to write backups into")
    parser.add_argument("--keep", type=int, default=14, help="backups of each kind to keep (default 14)")
    parser.add_argument("--media-dir", action="append", dest="media_dirs",
                        help=f"media directory relative to the database folder (default {', '.join(DEFAULT_MEDIA_DIRS)})")
    parser.add_argument("--json", action="store_true", help="also write a portable JSON export")
    parser.add_argument("--rsync", metavar="TARGET", help="copy the backup directory to this rsync target afterwards")
    args = parser.parse_args(argv)

    try:
        result = run_backup(args.database, args.dest, args.media_dirs or DEFAULT_MEDIA_DIRS,
                            args.keep, args.json)
    except Exception as exc:
        print(f"BACKUP FAILED: {exc}", file=sys.stderr)
        return 1

    print(f"backup ok: {', '.join(result['created'])} ({result['posts']} posts, "
          f"{result['media_files']} media files); pruned {len(result['removed'])} old file(s)")

    if args.rsync:
        proc = subprocess.run(["rsync", "-a", f"{args.dest.rstrip('/')}/", args.rsync],
                              capture_output=True, text=True)
        if proc.returncode != 0:
            print(f"OFF-SITE COPY FAILED (local backup is intact): {proc.stderr.strip()}", file=sys.stderr)
            return 2
        print(f"copied to {args.rsync}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
