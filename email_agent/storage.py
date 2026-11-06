import json
import os
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from datetime import datetime, timezone


class Ledger:
    """Atomic local outbox, human handoffs, and per-email telemetry."""
    def __init__(self, path):
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(str(path), timeout=120, isolation_level=None)
        os.chmod(path, 0o600)
        self.db.execute("CREATE TABLE IF NOT EXISTS emails (id TEXT PRIMARY KEY, result TEXT NOT NULL)")
        self.db.execute("CREATE TABLE IF NOT EXISTS mailbox_messages (mailbox TEXT NOT NULL, message_id TEXT NOT NULL, result TEXT NOT NULL, PRIMARY KEY (mailbox, message_id))")

    @contextmanager
    def transaction(self):
        self.db.execute("BEGIN IMMEDIATE")
        try:
            yield
            self.db.execute("COMMIT")
        except BaseException:
            self.db.execute("ROLLBACK")
            raise

    def get(self, email_id):
        row = self.db.execute("SELECT result FROM emails WHERE id = ?", (email_id,)).fetchone()
        return json.loads(row[0]) if row else None

    def save(self, result):
        self.db.execute("INSERT INTO emails VALUES (?, ?)", (result["email_id"], json.dumps(result, ensure_ascii=False)))

    def list(self, status):
        rows = self.db.execute("SELECT result FROM emails ORDER BY rowid").fetchall()
        return [item for row in rows for item in [json.loads(row[0])] if item["status"] == status]

    def close(self):
        self.db.close()

    def claim_delivery(self, mailbox, message_id, initial, *, retry_paused=False):
        with self.transaction():
            previous = self.get_delivery(mailbox, message_id)
            if previous is not None and not (retry_paused and previous["status"] == "paused"):
                return False
            now = datetime.now(timezone.utc).isoformat()
            initial.update(created_at=(previous or {}).get("created_at", now), updated_at=now)
            self.db.execute("INSERT OR REPLACE INTO mailbox_messages VALUES (?, ?, ?)", (mailbox, message_id, json.dumps(initial)))
            return True

    def get_delivery(self, mailbox, message_id):
        row = self.db.execute("SELECT result FROM mailbox_messages WHERE mailbox = ? AND message_id = ?", (mailbox, message_id)).fetchone()
        return json.loads(row[0]) if row else None

    def save_delivery(self, result):
        result["updated_at"] = datetime.now(timezone.utc).isoformat()
        self.db.execute("UPDATE mailbox_messages SET result = ? WHERE mailbox = ? AND message_id = ?",
                        (json.dumps(result, ensure_ascii=False), result["mailbox"], result["message_id"]))

    def deliveries(self):
        return [json.loads(row[0]) for row in self.db.execute("SELECT result FROM mailbox_messages ORDER BY rowid")]
