"""Postgres connection helper and a small plain-SQL migration runner.

SQLite stays the local store for the CLI demo and tests (see storage.py).
Postgres (Neon) is used only when DATABASE_URL is set.

Usage:
    python -m email_agent db migrate   # apply pending migrations
    python -m email_agent db status    # show applied and pending migrations
"""
import hashlib
import os
import re
from pathlib import Path

MIGRATIONS_DIR = Path(__file__).resolve().parents[1] / "migrations"
MIGRATION_NAME = re.compile(r"^(\d{4,})_[a-z0-9_]+\.sql$")
# Arbitrary constant so concurrent runners serialize on one advisory lock.
MIGRATION_LOCK_ID = 7_240_113

SCHEMA_MIGRATIONS = """
CREATE TABLE IF NOT EXISTS schema_migrations (
    version TEXT PRIMARY KEY,
    checksum TEXT NOT NULL,
    applied_at TIMESTAMPTZ NOT NULL DEFAULT now()
)
"""


class DatabaseError(Exception):
    """Safe message only; never includes the connection string."""


def database_url(env=None):
    env = os.environ if env is None else env
    url = env.get("DATABASE_URL", "").strip()
    return url or None


def connect(url=None):
    """Open a psycopg connection to DATABASE_URL (use Neon's pooled URL for the app)."""
    url = url or database_url()
    if not url:
        raise DatabaseError("DATABASE_URL is not set")
    try:
        import psycopg
    except ImportError:
        raise DatabaseError("psycopg is not installed; install requirements.txt") from None
    try:
        # Autocommit so each transaction() block below really commits.
        return psycopg.connect(url, autocommit=True)
    except Exception:
        raise DatabaseError("Could not connect to Postgres; check DATABASE_URL") from None


def migration_files(directory=MIGRATIONS_DIR):
    directory = Path(directory)
    files = []
    for path in sorted(directory.glob("*.sql")):
        if not MIGRATION_NAME.match(path.name):
            raise DatabaseError("Invalid migration file name: " + path.name)
        files.append(path)
    versions = [p.name.split("_", 1)[0] for p in files]
    if len(set(versions)) != len(versions):
        raise DatabaseError("Duplicate migration version")
    return files


def _checksum(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def migration_status(conn, directory=MIGRATIONS_DIR):
    with conn.transaction():
        conn.execute(SCHEMA_MIGRATIONS)
        applied = dict(conn.execute("SELECT version, checksum FROM schema_migrations").fetchall())
    result = []
    for path in migration_files(directory):
        version = path.name[:-4]
        checksum = _checksum(path.read_text(encoding="utf-8"))
        state = "pending"
        if version in applied:
            state = "applied" if applied[version] == checksum else "changed"
        result.append({"version": version, "state": state})
    return result


def migrate(conn, directory=MIGRATIONS_DIR):
    """Apply pending migrations in order, each in its own transaction. Safe to run repeatedly."""
    applied_now = []
    with conn.transaction():
        conn.execute(SCHEMA_MIGRATIONS)
    conn.execute("SELECT pg_advisory_lock(%s)", (MIGRATION_LOCK_ID,))
    try:
        for item in migration_status(conn, directory):
            if item["state"] == "changed":
                raise DatabaseError("Applied migration was modified: " + item["version"])
        for item in migration_status(conn, directory):
            if item["state"] != "pending":
                continue
            path = Path(directory) / (item["version"] + ".sql")
            sql = path.read_text(encoding="utf-8")
            with conn.transaction():
                conn.execute(sql)
                conn.execute("INSERT INTO schema_migrations (version, checksum) VALUES (%s, %s)",
                             (item["version"], _checksum(sql)))
            applied_now.append(item["version"])
    finally:
        conn.execute("SELECT pg_advisory_unlock(%s)", (MIGRATION_LOCK_ID,))
    return applied_now


def run(args):
    import json
    import sys
    try:
        conn = connect()
    except DatabaseError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    try:
        if args.db_command == "migrate":
            applied = migrate(conn)
            print(json.dumps({"applied": applied}, indent=2))
        else:
            print(json.dumps({"migrations": migration_status(conn)}, indent=2))
        return 0
    except DatabaseError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    finally:
        conn.close()
