"""Local runtime state and durable, continuously polled Gmail automation."""
import copy
import fcntl
import json
import os
import sqlite3
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from .configuration import load_configuration
from .engine import EmailAgent
from .gmail import GmailDemo, GmailError
from .gmail_auth import connect, write_private_json
from .storage import Ledger
from .subjects import SUBJECT_RULES_VERSION


def utc_now():
    return datetime.now(timezone.utc).isoformat()


class AgentMonitor:
    def __init__(self, config, directory, database, *, interval=5, send=False):
        if not 5 <= interval <= 300:
            raise ValueError("Polling interval must be between 5 and 300 seconds")
        self.config, self.directory, self.database = Path(config).resolve(), Path(directory).resolve(), Path(database).resolve()
        self.directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.path = self.directory / "agent-state.json"
        previous = json.loads(self.path.read_text()) if self.path.exists() else {}
        self.lock = threading.RLock()
        self.delivery_lock = threading.RLock()
        self.stop_event = threading.Event()
        self.thread = None
        self.interval, self.send = interval, send
        mode = "send" if send else "draft"
        same_mode = previous.get("mode") == mode
        since = previous.get("since_ms", int(time.time() * 1000)) if same_mode else int(time.time() * 1000)
        same_subject_rules = previous.get("subject_rules_version") == SUBJECT_RULES_VERSION
        self.state = {"status": "starting", "paused": False, "mode": mode,
                      "subject_rules_version": SUBJECT_RULES_VERSION,
                      "since_ms": since, "scan_after_ms": previous.get("scan_after_ms", since) if same_mode and same_subject_rules else since,
                      "started_at": utc_now(), "last_poll": None, "last_error": None,
                      "interval_seconds": interval, "pid": os.getpid(), "events": previous.get("events", [])[-30:]}
        self._persist()

    def _persist(self):
        write_private_json(self.path, self.state)

    def update(self, **values):
        with self.lock:
            self.state.update(values)
            try:
                self._persist()
            except OSError:
                self.state.update(paused=True, status="error", last_error="unable_to_save_agent_state")
                raise

    def can_send(self):
        with self.lock:
            return not self.state["paused"] and not self.stop_event.is_set()

    def control(self, action):
        if action not in ("pause", "resume"):
            raise ValueError("Unknown control action")
        with self.delivery_lock:
            self.update(paused=action == "pause", status="paused" if action == "pause" else "watching")
            self.record("agent_" + action)

    @contextmanager
    def delivery_guard(self):
        # A pause acknowledges only after any admitted remote send finishes.
        # Further sends must observe the paused state while holding this gate.
        with self.delivery_lock:
            yield

    def record(self, event, **values):
        item = {"time": utc_now(), "event": event, **values}
        with self.lock:
            self.state["events"] = [*self.state["events"], item][-30:]
            self._persist()
            path = self.directory / "agent.jsonl"
            with open(path, "a", encoding="utf-8") as handle:
                os.chmod(path, 0o600)
                handle.write(json.dumps(item, ensure_ascii=False) + "\n")
        print(json.dumps(item, ensure_ascii=False), flush=True)

    def start(self):
        self.thread = threading.Thread(target=self._worker, name="gmail-agent", daemon=True)
        self.thread.start()

    def stop(self):
        self.stop_event.set()
        self.update(paused=True, status="stopping")

    def poll_once(self, *, api=None, model=None):
        """One complete monitor cycle; external Gmail/model adapters may be injected."""
        if not self.can_send():
            return []
        started = time.monotonic()
        self.record("poll_started", mode=self.state["mode"], interval_seconds=self.interval)
        settings, configured_model, key_name = load_configuration(self.config)
        if model is None and not configured_model.api_key:
            raise GmailError("model_api_key_missing")
        model = model or configured_model
        demo = json.loads((self.directory / "demo.json").read_text())
        catalog = json.loads((self.directory / demo["catalog"]).read_text())
        owned_api = api is None
        api = api or connect(self.directory / "token.json")
        ledger = None
        try:
            ledger = Ledger(self.database)
            agent = EmailAgent(settings, catalog, model, ledger)
            processor = GmailDemo(api, agent, ledger, customer_email=demo.get("customer_email"),
                                  any_sender=demo.get("any_sender", False), subject_prefix=demo["subject_prefix"],
                                  delivery_mode="send" if self.send else "draft", can_send=self.can_send,
                                  received_after_ms=self.state["since_ms"], delivery_guard=self.delivery_guard,
                                  scan_after_ms=self.state["scan_after_ms"])
            cycle_started = int(time.time() * 1000)
            self.update(status="checking", last_poll=utc_now(), last_error=None)
            outcomes = processor.run_once(limit=5)
            if processor.scan_complete and self.can_send() and all(item["status"] != "paused" for item in outcomes):
                self.update(scan_after_ms=cycle_started)
            for outcome in outcomes:
                metrics = {}
                if outcome.get("pipeline_email_id"):
                    pipeline = ledger.get(outcome["pipeline_email_id"])
                    for call in pipeline.get("calls", []):
                        self.record("model_call", message_id=outcome["message_id"],
                                    **{key: call.get(key) for key in ("stage", "model", "input_tokens", "output_tokens",
                                                                    "cost_usd", "latency_ms", "error")})
                    metrics = {"cost_usd": pipeline.get("cost_usd"), "latency_ms": pipeline.get("latency_ms"),
                               "extraction_confidence": (pipeline.get("extraction") or {}).get("confidence"),
                               "verification_confidence": (pipeline.get("verification") or {}).get("confidence")}
                self.record(outcome["status"], message_id=outcome["message_id"], sender=outcome.get("sender"),
                            subject=outcome.get("subject"), reasons=outcome["reasons"], **metrics)
            self.record("poll_completed", processed=len(outcomes),
                        sent=sum(item["status"] == "sent" for item in outcomes),
                        human_review=sum(item["status"] in ("human_review", "send_uncertain", "draft_uncertain") for item in outcomes),
                        skipped=sum(item["status"] == "skipped" for item in outcomes),
                        scan_complete=processor.scan_complete, elapsed_ms=round((time.monotonic() - started) * 1000, 2))
            self.update(status="watching" if self.can_send() else "paused")
            return outcomes
        finally:
            if owned_api:
                api.close()
            if ledger is not None:
                ledger.close()

    def _worker(self):
        lock_handle = open(self.directory / "worker.lock", "a")
        try:
            fcntl.flock(lock_handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            lock_handle.close()
            self.update(paused=True, status="error", last_error="another_agent_is_already_running")
            return
        try:
            self.record("agent_started", mode=self.state["mode"], since_ms=self.state["since_ms"])
            while not self.stop_event.is_set():
                if not self.can_send():
                    self.stop_event.wait(1)
                    continue
                try:
                    self.poll_once()
                except Exception as exc:
                    code = str(exc) if isinstance(exc, GmailError) else "agent_processing_error"
                    self.update(status="error", last_error=code, last_poll=utc_now())
                    self.record("agent_error", reason=code)
                self.stop_event.wait(self.interval)
        finally:
            fcntl.flock(lock_handle, fcntl.LOCK_UN)
            lock_handle.close()

    def snapshot(self):
        with self.lock:
            runtime = copy.deepcopy(self.state)
        messages = []
        if self.database.exists():
            db = sqlite3.connect(self.database.as_uri() + "?mode=ro", uri=True, timeout=3)
            try:
                rows = db.execute("SELECT result FROM mailbox_messages ORDER BY rowid DESC LIMIT 200").fetchall()
                for row in rows:
                    delivery = json.loads(row[0])
                    pipeline = None
                    if delivery.get("pipeline_email_id"):
                        entry = db.execute("SELECT result FROM emails WHERE id = ?", (delivery["pipeline_email_id"],)).fetchone()
                        pipeline = json.loads(entry[0]) if entry else None
                    messages.append({**delivery, "pipeline": pipeline})
            except sqlite3.OperationalError:
                pass
            finally:
                db.close()
        settings = None
        try:
            settings, _, _ = load_configuration(self.config)
        except (ValueError, KeyError, OSError):
            pass
        return {"agent": runtime, "messages": messages,
                "rules": {"extraction": settings.extraction_threshold, "verification": settings.verification_threshold,
                          "refund_limit_usd": settings.refund_handoff_above_usd} if settings else {},
                "models": {"fast": settings.fast_model, "frontier": settings.frontier_model, "verify": settings.verify_model} if settings else {}}

    def mark_handled(self, mailbox, message_id):
        ledger = Ledger(self.database)
        try:
            with ledger.transaction():
                result = ledger.get_delivery(mailbox, message_id)
                if result is None or result["status"] not in ("human_review", "draft_uncertain", "send_uncertain", "send_pending", "draft_pending", "processing"):
                    raise ValueError("Message is not in the human review queue")
                result.update(handled=True, handled_at=utc_now())
                ledger.save_delivery(result)
        finally:
            ledger.close()
