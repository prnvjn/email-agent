import json
import tempfile
import unittest
import threading
import re
import io
from contextlib import redirect_stdout
from pathlib import Path

from email_agent.monitor import AgentMonitor
from email_agent import Ledger
from tests.test_agent import GOOD_DRAFT, GOOD_VERDICT, ROOT, ScriptedModel, extraction, known_order
from tests.test_gmail import GmailAPI, incoming


class InboxAPI(GmailAPI):
    def __init__(self, messages):
        super().__init__(messages[0])
        self.messages = {message["id"]: message for message in messages}
        self.ids = list(self.messages)
        self.queries = []

    def list_messages(self, query, limit):
        self.queries.append(query)
        ids = self.ids if limit is None else self.ids[:limit]
        return [{"id": message_id} for message_id in ids]

    def get_message(self, message_id):
        return self.messages[message_id]


class TimeFilteredInboxAPI(InboxAPI):
    def list_messages(self, query, limit):
        results = super().list_messages(query, limit)
        after = re.search(r" after:(\d+)", query)
        floor = int(after.group(1)) * 1000 if after else 0
        return [item for item in results if int(self.messages[item["id"]]["internalDate"]) > floor]


class MonitorTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        config = json.loads((ROOT / "config.json").read_text())
        config["provider"]["api_key_env"] = "NORTHSTAR_TEST_UNUSED"
        (self.root / "config.json").write_text(json.dumps(config))
        catalog = json.loads((ROOT / "data/company.json").read_text())
        catalog["demo_mode"] = "fictional_any_sender"
        (self.root / "company.json").write_text(json.dumps(catalog))
        (self.root / "demo.json").write_text(json.dumps({"customer_email": None, "any_sender": True,
                                                        "subject_prefix": "nordstar", "catalog": "company.json"}))
        self.monitor = AgentMonitor(self.root / "config.json", self.root, self.root / "mail.sqlite3", send=True)

    def email(self, body="Where is order NS-1001?", message_id="gmail1"):
        message = incoming(body=body, subject="nordstar", sender="third@example.test")
        message.update(id=message_id, internalDate=str(self.monitor.state["since_ms"] + 1000))
        return message

    def test_polling_sends_eligible_mail_and_exposes_the_decision_in_the_dashboard(self):
        api = InboxAPI([self.email()])
        outcomes = self.monitor.poll_once(api=api, model=ScriptedModel(known_order(), GOOD_DRAFT, GOOD_VERDICT))
        self.assertEqual(outcomes[0]["status"], "sent")
        self.assertEqual(len(api.sent), 1)
        snapshot = self.monitor.snapshot()
        self.assertEqual(snapshot["messages"][0]["pipeline"]["verification"]["confidence"], 0.99)
        self.assertEqual(snapshot["rules"]["refund_limit_usd"], "20.00")
        self.assertEqual(snapshot["agent"]["status"], "watching")
        self.assertTrue((self.root / "agent.jsonl").is_file())
        self.assertNotIn("api_key_env", json.dumps(snapshot))

    def test_terminal_telemetry_shows_idle_polls_in_the_same_persistent_log(self):
        api = InboxAPI([self.email()])
        api.ids = []
        terminal = io.StringIO()
        with redirect_stdout(terminal):
            self.monitor.poll_once(api=api, model=ScriptedModel())
        events = [json.loads(line) for line in terminal.getvalue().splitlines()]
        self.assertEqual([event["event"] for event in events], ["poll_started", "poll_completed"])
        self.assertEqual(events[-1]["processed"], 0)
        self.assertEqual(events[-1]["sent"], 0)
        self.assertGreaterEqual(events[-1]["elapsed_ms"], 0)
        self.assertEqual(events, [json.loads(line) for line in (self.root / "agent.jsonl").read_text().splitlines()])

    def test_terminal_telemetry_shows_model_usage_confidence_and_delivery_decision(self):
        api = InboxAPI([self.email()])
        terminal = io.StringIO()
        with redirect_stdout(terminal):
            self.monitor.poll_once(api=api, model=ScriptedModel(known_order(), GOOD_DRAFT, GOOD_VERDICT))
        events = [json.loads(line) for line in terminal.getvalue().splitlines()]
        calls = [event for event in events if event["event"] == "model_call"]
        self.assertEqual([call["stage"] for call in calls], ["extract", "draft", "verify"])
        self.assertEqual(calls[0]["input_tokens"], 100)
        self.assertEqual(calls[0]["cost_usd"], 0.001)
        self.assertTrue(all(call["message_id"] == "gmail1" for call in calls))
        sent = next(event for event in events if event["event"] == "sent")
        self.assertAlmostEqual(sent["cost_usd"], 0.003)
        self.assertEqual(sent["verification_confidence"], 0.99)
        self.assertGreaterEqual(sent["latency_ms"], 0)
        self.assertEqual(events[-1]["sent"], 1)
        self.assertNotIn("Where is order", terminal.getvalue())

    def test_pause_stops_polling_until_resume(self):
        api = InboxAPI([self.email()])
        self.monitor.control("pause")
        self.assertEqual(self.monitor.poll_once(api=api, model=ScriptedModel()), [])
        self.assertEqual(api.queries, [])
        self.assertTrue(self.monitor.snapshot()["agent"]["paused"])
        self.monitor.control("resume")
        result = self.monitor.poll_once(api=api, model=ScriptedModel(known_order(), GOOD_DRAFT, GOOD_VERDICT))
        self.assertEqual(result[0]["status"], "sent")

    def test_above_limit_refund_is_visible_for_a_human_and_never_sent(self):
        text = "Please refund $25.00"
        details = extraction(intent="refund", reference=None, amounts=[{"value": "25.00", "currency": "USD"}],
                             evidence={field: None for field in extraction()["evidence"]})
        details["evidence"].update(intent=text, amounts="$25.00", language=text)
        api = InboxAPI([self.email(text)])
        result = self.monitor.poll_once(api=api, model=ScriptedModel(details))
        self.assertEqual(result[0]["status"], "human_review")
        self.assertEqual(api.sent, [])
        item = self.monitor.snapshot()["messages"][0]
        self.assertIn("refund_above_auto_limit", item["reasons"])
        self.assertEqual(item["pipeline"]["policy_decision"]["amount_usd"], "25.00")
        self.monitor.mark_handled(item["mailbox"], item["message_id"])
        self.assertTrue(self.monitor.snapshot()["messages"][0]["handled"])
        self.assertEqual(api.sent, [])

    def test_mail_received_before_activation_is_not_automatically_replied_to(self):
        message = self.email()
        message["internalDate"] = "1000"
        api = InboxAPI([message])
        result = self.monitor.poll_once(api=api, model=ScriptedModel())
        self.assertEqual(result[0]["status"], "skipped")
        self.assertIn("before_activation", result[0]["reasons"])
        self.assertEqual(api.sent, [])

    def test_polling_skips_previously_processed_messages_to_find_new_ones(self):
        api = InboxAPI([self.email(), self.email(message_id="gmail2")])
        api.ids = ["gmail1"]
        self.monitor.poll_once(api=api, model=ScriptedModel(known_order(), GOOD_DRAFT, GOOD_VERDICT))
        api.ids = ["gmail1", "gmail2"]
        result = self.monitor.poll_once(api=api, model=ScriptedModel(known_order(), GOOD_DRAFT, GOOD_VERDICT))
        self.assertEqual([item["message_id"] for item in result], ["gmail2"])
        self.assertEqual(len(api.sent), 2)

    def test_processed_messages_do_not_hide_an_eligible_message_after_position_500(self):
        messages = [self.email(message_id="gmail" + str(i)) for i in range(501)]
        ledger = Ledger(self.monitor.database)
        for message in messages[:500]:
            ledger.claim_delivery("support@example.test", message["id"],
                                  {"mailbox": "support@example.test", "message_id": message["id"], "status": "sent"})
        ledger.close()
        api = InboxAPI(messages)
        outcomes = self.monitor.poll_once(api=api, model=ScriptedModel(known_order(), GOOD_DRAFT, GOOD_VERDICT))
        self.assertEqual([item["message_id"] for item in outcomes], ["gmail500"])
        self.assertEqual(len(api.sent), 1)

    def test_recent_mail_indexed_after_the_previous_poll_is_sent_once(self):
        self.monitor.update(since_ms=1000000, scan_after_ms=1300000)
        message = self.email()
        message["internalDate"] = "1200000"
        api = TimeFilteredInboxAPI([message])
        result = self.monitor.poll_once(api=api, model=ScriptedModel(known_order(), GOOD_DRAFT, GOOD_VERDICT))
        self.assertEqual(result[0]["status"], "sent")
        # A later overlapping scan may return the same message, but cannot send it twice.
        self.monitor.update(scan_after_ms=1300000)
        self.assertEqual(self.monitor.poll_once(api=api, model=ScriptedModel()), [])
        self.assertEqual(len(api.sent), 1)

    def test_upgrading_subject_rules_recovers_unprocessed_mail_since_original_activation(self):
        self.monitor.update(since_ms=1000000, scan_after_ms=1800000)
        previous = json.loads((self.root / "agent-state.json").read_text())
        previous.pop("subject_rules_version")
        (self.root / "agent-state.json").write_text(json.dumps(previous))
        restarted = AgentMonitor(self.root / "config.json", self.root, self.root / "mail.sqlite3", send=True)
        message = incoming(subject="[Northstar Demo] Order NS-1001", sender="third@example.test")
        message["internalDate"] = "1100000"
        api = TimeFilteredInboxAPI([message])
        result = restarted.poll_once(api=api, model=ScriptedModel(known_order(), GOOD_DRAFT, GOOD_VERDICT))
        self.assertEqual(result[0]["status"], "sent")
        self.assertEqual(len(api.sent), 1)

    def test_pause_acknowledgement_waits_for_the_admitted_send_gate(self):
        attempted, acknowledged = threading.Event(), threading.Event()
        def pause():
            attempted.set()
            self.monitor.control("pause")
            acknowledged.set()
        with self.monitor.delivery_guard():
            thread = threading.Thread(target=pause)
            thread.start()
            self.assertTrue(attempted.wait(1))
            self.assertFalse(acknowledged.wait(0.05))
        self.assertTrue(acknowledged.wait(1))
        thread.join(timeout=1)
        self.assertTrue(self.monitor.snapshot()["agent"]["paused"])


if __name__ == "__main__":
    unittest.main()
