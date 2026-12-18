import os
import shutil
import tempfile
import unittest
from pathlib import Path

from email_agent import db

TEST_URL = os.environ.get("TEST_DATABASE_URL", "")


class MigrationFileTests(unittest.TestCase):
    def test_migration_files_are_ordered_and_named(self):
        names = [p.name for p in db.migration_files()]
        self.assertEqual(names, sorted(names))
        self.assertEqual(names[0], "0001_schema_migrations.sql")

    def test_bad_migration_name_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "bad name.sql").write_text("SELECT 1;")
            with self.assertRaises(db.DatabaseError):
                db.migration_files(tmp)

    def test_database_url_reads_environment(self):
        self.assertIsNone(db.database_url({}))
        self.assertIsNone(db.database_url({"DATABASE_URL": "  "}))
        self.assertEqual(db.database_url({"DATABASE_URL": "postgresql://x"}), "postgresql://x")

    def test_connect_without_url_fails_safely(self):
        from unittest import mock
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("DATABASE_URL", None)
            with self.assertRaises(db.DatabaseError):
                db.connect("")
            with self.assertRaises(db.DatabaseError):
                db.connect(None)

    def test_sqlite_ledger_still_works(self):
        from email_agent.storage import Ledger
        with tempfile.TemporaryDirectory() as tmp:
            ledger = Ledger(Path(tmp) / "local.sqlite3")
            try:
                ledger.save({"email_id": "a", "status": "ready"})
                self.assertEqual(ledger.get("a")["status"], "ready")
            finally:
                ledger.close()


@unittest.skipUnless(TEST_URL, "TEST_DATABASE_URL is not set; skipping Postgres migration tests")
class PostgresMigrationTests(unittest.TestCase):
    def setUp(self):
        self.conn = db.connect(TEST_URL)
        self.conn.autocommit = True
        self.conn.execute("DROP TABLE IF EXISTS schema_migrations")
        self.conn.execute("DROP TABLE IF EXISTS migration_test_marker")

    def tearDown(self):
        self.conn.execute("DROP TABLE IF EXISTS migration_test_marker")
        self.conn.close()

    def test_migrate_is_idempotent(self):
        first = db.migrate(self.conn)
        self.assertEqual(first, ["0001_schema_migrations"])
        second = db.migrate(self.conn)
        self.assertEqual(second, [])
        rows = self.conn.execute("SELECT version FROM schema_migrations").fetchall()
        self.assertEqual(rows, [("0001_schema_migrations",)])

    def test_status_reports_pending_then_applied(self):
        self.assertEqual(db.migration_status(self.conn)[0]["state"], "pending")
        db.migrate(self.conn)
        self.assertEqual(db.migration_status(self.conn)[0]["state"], "applied")

    def test_new_migration_applies_once_and_changed_migration_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            for path in db.migration_files():
                shutil.copy(path, tmp)
            db.migrate(self.conn, tmp)
            extra = Path(tmp, "0002_marker.sql")
            extra.write_text("CREATE TABLE IF NOT EXISTS migration_test_marker (id INT);\n")
            self.assertEqual(db.migrate(self.conn, tmp), ["0002_marker"])
            self.assertEqual(db.migrate(self.conn, tmp), [])
            extra.write_text("CREATE TABLE IF NOT EXISTS migration_test_marker (id BIGINT);\n")
            with self.assertRaises(db.DatabaseError):
                db.migrate(self.conn, tmp)

    def test_failed_migration_is_not_recorded(self):
        with tempfile.TemporaryDirectory() as tmp:
            for path in db.migration_files():
                shutil.copy(path, tmp)
            Path(tmp, "0002_broken.sql").write_text("CREATE TABLE broken (;")
            with self.assertRaises(Exception):
                db.migrate(self.conn, tmp)
            versions = [r[0] for r in self.conn.execute("SELECT version FROM schema_migrations").fetchall()]
            self.assertNotIn("0002_broken", versions)


if __name__ == "__main__":
    unittest.main()
