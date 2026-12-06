"""SQLite connection helper and versioned schema migrations.

All code should open the database through :func:`connect` so every connection
gets the same pragmas, and add schema changes as a new entry at the end of
``MIGRATIONS`` (never edit or reorder applied ones).

The older ad-hoc, idempotent column checks in ``app.migrate_database`` keep
running as before; anything new belongs here.
"""
import sqlite3

BUSY_TIMEOUT_MS = 5000


def connect(path, row_factory=None):
    """Open a connection with WAL journaling and a busy timeout.

    WAL lets readers and the single writer proceed concurrently (page views are
    written on every request); the busy timeout makes writers wait instead of
    failing immediately with "database is locked". WAL is persistent in the
    database file, so setting it on every connect is cheap and idempotent.
    """
    conn = sqlite3.connect(path, timeout=BUSY_TIMEOUT_MS / 1000)
    if row_factory is not None:
        conn.row_factory = row_factory
    conn.execute(f"PRAGMA busy_timeout = {BUSY_TIMEOUT_MS}")
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA synchronous = NORMAL")
    return conn


def _has_column(conn, table, column):
    return any(r[1] == column for r in conn.execute(f"PRAGMA table_info({table})"))


def _m001_post_views_time_spent(conn):
    # Present in the production database but missing from init_db.py, which made
    # production backups impossible to import into a fresh install.
    if not _has_column(conn, "post_views", "time_spent"):
        conn.execute("ALTER TABLE post_views ADD COLUMN time_spent INTEGER DEFAULT 0")


def _m002_authors_login_lockout(conn):
    # Per-account brute-force protection (the IP rate limit alone does not stop
    # a distributed guesser).
    if not _has_column(conn, "authors", "failed_logins"):
        conn.execute("ALTER TABLE authors ADD COLUMN failed_logins INTEGER DEFAULT 0")
    if not _has_column(conn, "authors", "locked_until"):
        conn.execute("ALTER TABLE authors ADD COLUMN locked_until INTEGER DEFAULT 0")


def _m003_passkeys(conn):
    # WebAuthn credentials. Binary values are stored base64url-encoded so the
    # JSON backup/export format keeps working.
    conn.execute("""
        CREATE TABLE IF NOT EXISTS passkeys (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            author_id INTEGER NOT NULL,
            credential_id TEXT NOT NULL UNIQUE,
            public_key TEXT NOT NULL,
            sign_count INTEGER NOT NULL DEFAULT 0,
            name TEXT,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            last_used_at DATETIME
        )""")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_passkeys_author ON passkeys(author_id)")


# (version, description, callable(conn)). Append only.
MIGRATIONS = [
    (1, "post_views.time_spent", _m001_post_views_time_spent),
    (2, "authors.failed_logins / locked_until", _m002_authors_login_lockout),
    (3, "passkeys (WebAuthn credentials)", _m003_passkeys),
]


def derived_tables(conn):
    """Tables that are rebuilt from other data and must never be backed up or restored.

    That is every FTS5/virtual table plus its shadow tables (``posts_fts_data``,
    ``posts_fts_idx``...), and the migration bookkeeping table. Restoring FTS
    internals row by row corrupts the index; rebuild it instead.
    """
    names = {"schema_version"}
    virtual = [r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND sql LIKE 'CREATE VIRTUAL TABLE%'")]
    all_tables = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")]
    for v in virtual:
        names.add(v)
        names.update(t for t in all_tables if t.startswith(v + "_"))
    return names


def rebuild_fts(conn):
    """Rebuild every FTS5 index from its content table (no-op if there are none)."""
    for (name,) in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND sql LIKE 'CREATE VIRTUAL TABLE%fts5%'").fetchall():
        conn.execute(f"INSERT INTO {name}({name}) VALUES('rebuild')")


def current_version(conn):
    conn.execute(
        "CREATE TABLE IF NOT EXISTS schema_version ("
        "version INTEGER PRIMARY KEY, description TEXT, applied_at DATETIME DEFAULT CURRENT_TIMESTAMP)"
    )
    row = conn.execute("SELECT MAX(version) FROM schema_version").fetchone()
    return row[0] or 0


def run_migrations(path):
    """Apply pending migrations in order, each in its own transaction.

    Returns the list of applied versions. Tables that do not exist yet (a
    database not initialised by init_db.py) are skipped by the migration itself
    failing loudly, so call this after the base schema exists.
    """
    conn = connect(path)
    applied = []
    try:
        done = current_version(conn)
        for version, description, fn in MIGRATIONS:
            if version <= done:
                continue
            try:
                conn.execute("BEGIN")
                fn(conn)
                conn.execute(
                    "INSERT INTO schema_version (version, description) VALUES (?, ?)",
                    (version, description),
                )
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            applied.append(version)
    finally:
        conn.close()
    return applied
