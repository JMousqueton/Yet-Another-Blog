#!/usr/bin/env python3
"""
Database Import Script
Imports JSON backup file into SQLite database.

Usage:
    python import_db.py backup.json --database ../blog.db
    python import_db.py backup.json --database ../blog.db -F  # Force wipe before import
"""

import sqlite3
import json
import argparse
import sys
from pathlib import Path

import sys as _sys
from pathlib import Path as _Path
_sys.path.insert(0, str(_Path(__file__).resolve().parent.parent))
from database import connect, derived_tables, rebuild_fts, run_migrations  # noqa: E402


def get_table_names(cursor):
    """Get all table names from the database."""
    cursor.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")
    return [row[0] for row in cursor.fetchall() if row[0] != 'sqlite_sequence']


def wipe_database(cursor, skip):
    """Delete all data from all real tables (derived tables such as the FTS index are left alone)."""
    tables = [t for t in get_table_names(cursor) if t not in skip]

    if not tables:
        print("⚠️  No tables to wipe")
        return

    print(f"🗑️  Wiping {len(tables)} table(s)...")

    cursor.execute("PRAGMA foreign_keys = OFF")

    for table in tables:
        print(f"  → Deleting {table}...", end=" ")
        cursor.execute(f"DELETE FROM {table}")
        print(f"✓ ({cursor.rowcount} rows)")

    cursor.execute("PRAGMA foreign_keys = ON")
    print("✓ Database wiped")


def import_table(cursor, table_name, table_data):
    """Import data into a single table.

    Columns the target table doesn't have are dropped with a warning instead of
    failing the whole table (e.g. a backup from a newer/older schema).
    """
    rows = table_data.get('rows', [])
    if not rows:
        return 0

    cursor.execute(f"PRAGMA table_info({table_name})")
    target_cols = {r[1] for r in cursor.fetchall()}
    if not target_cols:
        raise sqlite3.OperationalError(f"table {table_name} does not exist in the target database")

    columns = [c for c in rows[0].keys() if c in target_cols]
    dropped = [c for c in rows[0].keys() if c not in target_cols]
    if dropped:
        print(f"\n  ⚠️  Ignoring columns not in target schema: {', '.join(dropped)}", end="")

    sql = f"INSERT INTO {table_name} ({','.join(columns)}) VALUES ({','.join('?' for _ in columns)})"

    inserted = 0
    for row in rows:
        try:
            cursor.execute(sql, [row.get(col) for col in columns])
            inserted += 1
        except sqlite3.IntegrityError as e:
            print(f"\n  ⚠️  Skipped row in {table_name}: {e}")

    return inserted


def import_database(db_path, input_file, force_wipe=False):
    """Import JSON backup into database."""
    try:
        with Path(input_file).open('r', encoding='utf-8') as f:
            import_data = json.load(f)

        if 'tables' not in import_data:
            print("❌ Invalid JSON format: 'tables' key not found", file=sys.stderr)
            return False

        # Make sure the target has the current schema before importing.
        run_migrations(str(db_path))

        conn = connect(str(db_path))
        cursor = conn.cursor()
        skip = derived_tables(conn)

        metadata = import_data.get('metadata', {})
        export_date = metadata.get('export_date') or import_data.get('export_date')
        print(f"📥 Importing backup from: {input_file}")
        if export_date:
            print(f"📅 Exported on: {export_date}")
        print()

        if force_wipe:
            response = input("⚠️  Force wipe enabled. This will DELETE ALL DATA. Continue? [y/N]: ")
            if response.lower() != 'y':
                print("❌ Import cancelled")
                return False
            # Deleting rows fires FTS triggers; make sure the index is consistent first
            # so a previously damaged index can't abort the wipe.
            rebuild_fts(conn)
            wipe_database(cursor, skip)
            print()

        # Older backups include FTS internals; restoring those corrupts the index.
        tables = {n: d for n, d in import_data['tables'].items() if n not in skip}
        ignored = sorted(set(import_data['tables']) - set(tables))
        if ignored:
            print(f"⏭️  Skipping derived tables (rebuilt automatically): {', '.join(ignored)}")

        print(f"📊 Importing {len(tables)} table(s)...")

        total_rows = 0
        try:
            for table_name, table_data in tables.items():
                print(f"  → {table_name}...", end=" ")
                try:
                    row_count = import_table(cursor, table_name, table_data)
                    total_rows += row_count
                    print(f"✓ ({row_count} rows)")
                except sqlite3.Error as e:
                    print(f"❌ Error: {e}")

            rebuild_fts(conn)
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
        finally:
            conn.close()

        print("\n✅ Database imported successfully!")
        print(f"📦 Total rows imported: {total_rows}")
        return True

    except FileNotFoundError:
        print(f"❌ Error: Input file not found: {input_file}", file=sys.stderr)
        return False
    except json.JSONDecodeError as e:
        print(f"❌ JSON parsing error: {e}", file=sys.stderr)
        return False
    except sqlite3.Error as e:
        print(f"❌ Database error: {e}", file=sys.stderr)
        return False
    except Exception as e:
        print(f"❌ Unexpected error: {e}", file=sys.stderr)
        return False


def main():
    parser = argparse.ArgumentParser(
        description='Import JSON backup file into SQLite database',
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  python import_db.py backup.json --database ../blog.db
  python import_db.py backup.json --database ../blog.db -F  # Force wipe first
  python import_db.py data/backup.json --database /path/to/blog.db
        """
    )
    
    parser.add_argument(
        'input',
        help='Input JSON file path'
    )
    
    parser.add_argument(
        '--database',
        required=True,
        help='Path to SQLite database file'
    )
    
    parser.add_argument(
        '-F', '--force',
        action='store_true',
        help='Force wipe database before import (WARNING: deletes all existing data)'
    )
    
    args = parser.parse_args()
    
    # Validate input file exists
    if not Path(args.input).exists():
        print(f"❌ Error: Input file not found: {args.input}", file=sys.stderr)
        sys.exit(1)
    
    # Validate database exists (unless forcing wipe)
    db_path = Path(args.database)
    if not db_path.exists() and not args.force:
        print(f"❌ Error: Database file not found: {args.database}", file=sys.stderr)
        print("💡 Use -F flag to create new database", file=sys.stderr)
        sys.exit(1)
    
    # Import database
    success = import_database(db_path, args.input, args.force)
    sys.exit(0 if success else 1)


if __name__ == '__main__':
    main()
