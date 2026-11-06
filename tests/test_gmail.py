import base64
import json
import tempfile
import unittest
from email import policy
from email.message import EmailMessage
from email.parser import BytesParser
from pathlib import Path

from email_agent import EmailAgent, Ledger, ModelError, Settings
from email_agent.gmail import GmailDemo
from email_agent.gmail import GmailError
from email_agent.gmail_auth import GmailHTTP
from tests.test_agent import GOOD_DRAFT, GOOD_VERDICT, ROOT, ScriptedModel, known_order


def incoming(body="Where is order NS-1001?", subject="[Northstar Demo] Order status", sender="alex@example.test"):
    message = EmailMessage()
    message["From"] = sender
    message["To"] = "support@example.test"
    message["Subject"] = subject
    message["Message-ID"] = "<customer-message@example.test>"
    message["References"] = "<earlier@example.test>"
    message.set_content(body)
    return {"id": "gmail1", "threadId": "thread1", "labelIds": ["INBOX"],
            "raw": base64.urlsafe_b64encode(message.as_bytes()).decode()}


class GmailAPI:
    """External Gmail API test adapter. The processing pipeline is real."""
    def __init__(self, message):
        self.message = message
        self.drafts = []
        self.fail_draft = False
        self.sent = []
        self.fail_send = False

    def profile(self):
        return {"emailAddress": "support@example.test"}

    def get_message(self, message_id):
        return self.message

    def create_draft(self, payload):
        self.drafts.append(payload)
        if self.fail_draft:
            raise OSError("uncertain remote response")
        return {"id": "draft1", "message": {"id": "draft-message1", "threadId": "thread1"}}

    def send_message(self, payload):
        self.sent.append(payload)
        if self.fail_send:
            raise OSError("uncertain send response")
        return {"id": "sent1", "threadId": "thread1"}


class GmailTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ledger = Ledger(Path(self.tmp.name) / "mail.sqlite3")
        self.addCleanup(self.ledger.close)
        self.catalog = json.loads((ROOT / "data/company.json").read_text())

    def demo(self, api, *responses):
        agent = EmailAgent(Settings("fast", "frontier", "verifier"), self.catalog, ScriptedModel(*responses), self.ledger)
        return GmailDemo(api, agent, self.ledger, customer_email="alex@example.test")

    def test_verified_demo_email_creates_a_threaded_draft_only_once(self):
        api = GmailAPI(incoming())
        demo = self.demo(api, known_order(), GOOD_DRAFT, GOOD_VERDICT)
        result = demo.process("gmail1")
        self.assertEqual(result["status"], "draft_created")
        self.assertEqual(result["draft_id"], "draft1")
        self.assertEqual(demo.process("gmail1"), result)
        self.assertEqual(len(api.drafts), 1)
        payload = api.drafts[0]["message"]
        draft = BytesParser(policy=policy.default).parsebytes(base64.urlsafe_b64decode(payload["raw"]))
        self.assertEqual(payload["threadId"], "thread1")
        self.assertEqual(draft["To"], "alex@example.test")
        self.assertEqual(draft["In-Reply-To"], "<customer-message@example.test>")
        self.assertIn("<earlier@example.test>", draft["References"])
        self.assertIn("[orders/NS-1001]", draft.get_content())

    def test_upset_customer_creates_a_handoff_without_a_gmail_draft(self):
        details = known_order(sentiment="upset")
        details["evidence"]["sentiment"] = "furious"
        api = GmailAPI(incoming("I am furious. Where is order NS-1001?"))
        result = self.demo(api, details).process("gmail1")
        self.assertEqual(result["status"], "human_review")
        self.assertIn("customer_upset", result["reasons"])
        self.assertEqual(api.drafts, [])
        self.assertIsNotNone(self.ledger.get(result["pipeline_email_id"])["handoff"])

    def test_unrelated_mail_and_unapproved_sender_are_never_given_to_models(self):
        for number, message in enumerate([incoming(subject="Private message"), incoming(sender="someone@example.test")]):
            with self.subTest(number=number):
                message["id"] = "unrelated" + str(number)
                api = GmailAPI(message)
                result = self.demo(api).process(message["id"])
                self.assertEqual(result["status"], "skipped")
                self.assertIsNone(result["pipeline_email_id"])
                self.assertEqual(api.drafts, [])

    def test_uncertain_draft_creation_is_not_automatically_retried(self):
        api = GmailAPI(incoming())
        api.fail_draft = True
        demo = self.demo(api, known_order(), GOOD_DRAFT, GOOD_VERDICT)
        result = demo.process("gmail1")
        self.assertEqual(result["status"], "draft_uncertain")
        self.assertIsNotNone(result["handoff"])
        self.assertEqual(demo.process("gmail1"), result)
        self.assertEqual(len(api.drafts), 1)

    def test_different_gmail_messages_with_identical_text_are_processed_individually(self):
        api = GmailAPI(incoming())
        demo = self.demo(api, known_order(), GOOD_DRAFT, GOOD_VERDICT, known_order(), GOOD_DRAFT, GOOD_VERDICT)
        first = demo.process("gmail1")
        api.message["id"] = "gmail2"
        second = demo.process("gmail2")
        self.assertNotEqual(first["pipeline_email_id"], second["pipeline_email_id"])
        self.assertEqual(len(api.drafts), 2)

    def test_a_reply_to_override_cannot_redirect_the_demo_draft(self):
        data = incoming()
        message = BytesParser(policy=policy.default).parsebytes(base64.urlsafe_b64decode(data["raw"]))
        message["Reply-To"] = "attacker@example.test"
        data["raw"] = base64.urlsafe_b64encode(message.as_bytes()).decode()
        api = GmailAPI(data)
        result = self.demo(api).process("gmail1")
        self.assertEqual(result["status"], "human_review")
        self.assertIn("reply_to_mismatch", result["reasons"])
        self.assertEqual(api.drafts, [])

    def test_attachments_go_to_human_review(self):
        data = incoming()
        message = BytesParser(policy=policy.default).parsebytes(base64.urlsafe_b64decode(data["raw"]))
        message.add_attachment(b"invoice bytes", maintype="application", subtype="pdf", filename="invoice.pdf")
        data["raw"] = base64.urlsafe_b64encode(message.as_bytes()).decode()
        result = self.demo(GmailAPI(data)).process("gmail1")
        self.assertEqual(result["status"], "human_review")
        self.assertIn("attachment_requires_review", result["reasons"])

    def test_pending_draft_from_a_previous_process_is_not_created_again(self):
        state = {"mailbox": "support@example.test", "message_id": "gmail1", "status": "draft_pending"}
        self.ledger.claim_delivery("support@example.test", "gmail1", state)
        api = GmailAPI(incoming())
        result = self.demo(api).process("gmail1")
        self.assertEqual(result, state)
        self.assertEqual(api.drafts, [])

    def test_official_http_adapter_creates_a_draft_with_no_send_request(self):
        class Session:
            def __init__(self):
                self.calls = []
            def request(self, method, url, **kwargs):
                self.calls.append((method, url, kwargs))
                class Response:
                    status_code = 200
                    def json(self):
                        return {"id": "created-draft"}
                return Response()
        session = Session()
        result = GmailHTTP(session).create_draft({"message": {"raw": "example", "threadId": "thread1"}})
        self.assertEqual(result["id"], "created-draft")
        self.assertEqual(session.calls[0][:2], ("POST", "https://gmail.googleapis.com/gmail/v1/users/me/drafts"))
        self.assertFalse(session.calls[0][2]["allow_redirects"])

    def test_http_adapter_hides_remote_error_bodies(self):
        class Session:
            def request(self, *args, **kwargs):
                class Response:
                    status_code = 403
                    text = "secret-token-and-private-body"
                return Response()
        with self.assertRaises(GmailError) as raised:
            GmailHTTP(Session()).profile()
        self.assertEqual(str(raised.exception), "gmail_http_403")

    def test_automated_demo_messages_are_skipped_without_drafting(self):
        data = incoming()
        message = BytesParser(policy=policy.default).parsebytes(base64.urlsafe_b64decode(data["raw"]))
        message["Auto-Submitted"] = "auto-replied"
        data["raw"] = base64.urlsafe_b64encode(message.as_bytes()).decode()
        api = GmailAPI(data)
        result = self.demo(api).process("gmail1")
        self.assertEqual(result["status"], "skipped")
        self.assertIn("automated_message", result["reasons"])
        self.assertEqual(api.drafts, [])

    def test_multiple_inline_bodies_cannot_hide_a_second_customer_request(self):
        data = incoming()
        message = BytesParser(policy=policy.default).parsebytes(base64.urlsafe_b64decode(data["raw"]))
        message.make_mixed()
        second = EmailMessage()
        second.set_content("Cancel the order too.")
        message.attach(second)
        data["raw"] = base64.urlsafe_b64encode(message.as_bytes()).decode()
        api = GmailAPI(data)
        result = self.demo(api, known_order(), GOOD_DRAFT, GOOD_VERDICT).process("gmail1")
        self.assertEqual(result["status"], "human_review")
        self.assertIn("ambiguous_mime_body", result["reasons"])
        self.assertEqual(api.drafts, [])

    def test_unrelated_message_with_an_attachment_is_skipped_before_body_review(self):
        data = incoming(subject="Unrelated private email", sender="someone@example.test")
        message = BytesParser(policy=policy.default).parsebytes(base64.urlsafe_b64decode(data["raw"]))
        message.add_attachment(b"private-file", maintype="application", subtype="pdf", filename="private.pdf")
        data["raw"] = base64.urlsafe_b64encode(message.as_bytes()).decode()
        api = GmailAPI(data)
        result = self.demo(api).process("gmail1")
        self.assertEqual(result["status"], "skipped")
        self.assertIn("outside_demo_subject", result["reasons"])
        self.assertIsNone(result["pipeline_email_id"])

    def test_model_outage_keeps_a_durable_gmail_handoff_and_available_evidence(self):
        api = GmailAPI(incoming())
        demo = self.demo(api, known_order(), ModelError("provider_http_503"))
        result = demo.process("gmail1")
        self.assertEqual(result["status"], "human_review")
        self.assertIn("provider_http_503", result["reasons"])
        self.assertEqual(result["handoff"]["source_records"], ["orders/NS-1001"])
        self.assertEqual(self.ledger.get_delivery("support@example.test", "gmail1"), result)
        self.assertEqual(api.drafts, [])

    def test_normal_plain_html_alternatives_still_create_one_draft(self):
        data = incoming()
        message = BytesParser(policy=policy.default).parsebytes(base64.urlsafe_b64decode(data["raw"]))
        message.add_alternative("<p>Where is order NS-1001?</p>", subtype="html")
        data["raw"] = base64.urlsafe_b64encode(message.as_bytes()).decode()
        api = GmailAPI(data)
        result = self.demo(api, known_order(), GOOD_DRAFT, GOOD_VERDICT).process("gmail1")
        self.assertEqual(result["status"], "draft_created")
        self.assertEqual(len(api.drafts), 1)

    def test_any_sender_can_use_the_explicit_fictional_demo_with_nordstar_subject(self):
        self.catalog["demo_mode"] = "fictional_any_sender"
        api = GmailAPI(incoming(sender="third@example.test", subject="Nordstar order status"))
        agent = EmailAgent(Settings("fast", "frontier", "verifier"), self.catalog,
                           ScriptedModel(known_order(), GOOD_DRAFT, GOOD_VERDICT), self.ledger)
        demo = GmailDemo(api, agent, self.ledger, any_sender=True, subject_prefix="nordstar")
        result = demo.process("gmail1")
        self.assertEqual(result["status"], "draft_created")
        draft = BytesParser(policy=policy.default).parsebytes(base64.urlsafe_b64decode(api.drafts[0]["message"]["raw"]))
        self.assertEqual(draft["To"], "third@example.test")
        self.assertIn("[orders/NS-1001]", draft.get_content())

    def test_any_sender_mode_cannot_remap_an_unmarked_catalog(self):
        agent = EmailAgent(Settings("fast", "frontier", "verifier"), self.catalog, ScriptedModel(), self.ledger)
        with self.assertRaises(ValueError):
            GmailDemo(GmailAPI(incoming()), agent, self.ledger, any_sender=True, subject_prefix="nordstar")

    def test_any_sender_search_still_requires_the_subject_and_inbox(self):
        class SearchAPI(GmailAPI):
            def list_messages(self, query, limit):
                self.query = query
                return []
        self.catalog["demo_mode"] = "fictional_any_sender"
        api = SearchAPI(incoming())
        agent = EmailAgent(Settings("fast", "frontier", "verifier"), self.catalog, ScriptedModel(), self.ledger)
        demo = GmailDemo(api, agent, self.ledger, any_sender=True, subject_prefix="nordstar")
        self.assertEqual(demo.run_once(), [])
        self.assertEqual(api.query, 'in:inbox {subject:"nordstar" subject:"northstar"}')

    def test_any_sender_mode_still_skips_unrelated_subjects(self):
        self.catalog["demo_mode"] = "fictional_any_sender"
        api = GmailAPI(incoming(sender="third@example.test", subject="Private message"))
        agent = EmailAgent(Settings("fast", "frontier", "verifier"), self.catalog, ScriptedModel(), self.ledger)
        result = GmailDemo(api, agent, self.ledger, any_sender=True, subject_prefix="nordstar").process("gmail1")
        self.assertEqual(result["status"], "skipped")
        self.assertEqual(api.drafts, [])

    def test_auto_send_only_sends_a_verified_reply_once(self):
        api = GmailAPI(incoming())
        agent = EmailAgent(Settings("fast", "frontier", "verifier"), self.catalog,
                           ScriptedModel(known_order(), GOOD_DRAFT, GOOD_VERDICT), self.ledger)
        demo = GmailDemo(api, agent, self.ledger, customer_email="alex@example.test", delivery_mode="send")
        result = demo.process("gmail1")
        self.assertEqual(result["status"], "sent")
        self.assertEqual(result["sent_message_id"], "sent1")
        self.assertEqual(demo.process("gmail1"), result)
        self.assertEqual(len(api.sent), 1)
        self.assertEqual(api.drafts, [])

    def test_auto_send_uncertain_response_is_never_retried(self):
        api = GmailAPI(incoming())
        api.fail_send = True
        agent = EmailAgent(Settings("fast", "frontier", "verifier"), self.catalog,
                           ScriptedModel(known_order(), GOOD_DRAFT, GOOD_VERDICT), self.ledger)
        demo = GmailDemo(api, agent, self.ledger, customer_email="alex@example.test", delivery_mode="send")
        result = demo.process("gmail1")
        self.assertEqual(result["status"], "send_uncertain")
        self.assertIsNotNone(result["handoff"])
        self.assertEqual(demo.process("gmail1"), result)
        self.assertEqual(len(api.sent), 1)

    def test_pausing_before_send_holds_reply_until_resume(self):
        api = GmailAPI(incoming())
        agent = EmailAgent(Settings("fast", "frontier", "verifier"), self.catalog,
                           ScriptedModel(known_order(), GOOD_DRAFT, GOOD_VERDICT), self.ledger)
        enabled = [False]
        demo = GmailDemo(api, agent, self.ledger, customer_email="alex@example.test", delivery_mode="send", can_send=lambda: enabled[0])
        self.assertEqual(demo.process("gmail1")["status"], "paused")
        self.assertEqual(api.sent, [])
        enabled[0] = True
        self.assertEqual(demo.process("gmail1")["status"], "sent")
        self.assertEqual(len(api.sent), 1)

    def test_failed_verification_never_autosends(self):
        api = GmailAPI(incoming())
        agent = EmailAgent(Settings("fast", "frontier", "verifier"), self.catalog,
                           ScriptedModel(known_order(), GOOD_DRAFT, {**GOOD_VERDICT, "confidence": 0.5}), self.ledger)
        result = GmailDemo(api, agent, self.ledger, customer_email="alex@example.test", delivery_mode="send").process("gmail1")
        self.assertEqual(result["status"], "human_review")
        self.assertEqual(api.sent, [])

    def test_autoreplies_never_reply_to_the_connected_mailbox_itself(self):
        api = GmailAPI(incoming(sender="support@example.test"))
        self.catalog["demo_mode"] = "fictional_any_sender"
        agent = EmailAgent(Settings("fast", "frontier", "verifier"), self.catalog, ScriptedModel(), self.ledger)
        result = GmailDemo(api, agent, self.ledger, any_sender=True, delivery_mode="send").process("gmail1")
        self.assertEqual(result["status"], "skipped")
        self.assertIn("self_reply_blocked", result["reasons"])
        self.assertEqual(api.sent, [])

    def test_send_permission_is_checked_again_after_pending_state_is_saved(self):
        api = GmailAPI(incoming())
        agent = EmailAgent(Settings("fast", "frontier", "verifier"), self.catalog,
                           ScriptedModel(known_order(), GOOD_DRAFT, GOOD_VERDICT), self.ledger)
        checks = []
        def allowed():
            checks.append(True)
            return len(checks) == 1
        result = GmailDemo(api, agent, self.ledger, customer_email="alex@example.test", delivery_mode="send", can_send=allowed).process("gmail1")
        self.assertEqual(result["status"], "paused")
        self.assertEqual(api.sent, [])

    def test_demo_subject_matching_accepts_brand_variants_and_reply_prefixes(self):
        subjects = ["[Northstar Demo] Order NS-1001", "Re: [Northstar Demo] Order NS-1001",
                    "Fwd: Nordstar order", "Order NS-1001 - NORTHSTAR", "nordstar Order NS-1001",
                    "  FW: re: northstar order status  "]
        for number, subject in enumerate(subjects):
            with self.subTest(subject=subject):
                data = incoming(subject=subject)
                data["id"] = "variant" + str(number)
                api = GmailAPI(data)
                agent = EmailAgent(Settings("fast", "frontier", "verifier"), self.catalog,
                                   ScriptedModel(known_order(), GOOD_DRAFT, GOOD_VERDICT), self.ledger)
                result = GmailDemo(api, agent, self.ledger, customer_email="alex@example.test", subject_prefix="nordstar").process(data["id"])
                self.assertEqual(result["status"], "draft_created")

    def test_similarly_named_subjects_are_not_given_to_models(self):
        for number, subject in enumerate(["Northstarlabs newsletter", "nordstarfish receipt", "Order NS-1001"]):
            with self.subTest(subject=subject):
                data = incoming(subject=subject)
                data["id"] = "unmatched" + str(number)
                api = GmailAPI(data)
                agent = EmailAgent(Settings("fast", "frontier", "verifier"), self.catalog, ScriptedModel(), self.ledger)
                result = GmailDemo(api, agent, self.ledger, customer_email="alex@example.test", subject_prefix="nordstar").process(data["id"])
                self.assertEqual(result["status"], "skipped")
                self.assertIn("outside_demo_subject", result["reasons"])
                self.assertEqual(api.drafts, [])

    def test_custom_subject_tags_accept_reply_prefixes_without_accepting_brand_aliases(self):
        for number, subject in enumerate(["Re: Fwd: [Support Test] Order", "Northstar order"]):
            with self.subTest(subject=subject):
                data = incoming(subject=subject)
                data["id"] = "custom" + str(number)
                api = GmailAPI(data)
                responses = (known_order(), GOOD_DRAFT, GOOD_VERDICT) if number == 0 else ()
                agent = EmailAgent(Settings("fast", "frontier", "verifier"), self.catalog, ScriptedModel(*responses), self.ledger)
                result = GmailDemo(api, agent, self.ledger, customer_email="alex@example.test", subject_prefix="[Support Test]").process(data["id"])
                self.assertEqual(result["status"], "draft_created" if number == 0 else "skipped")


if __name__ == "__main__":
    unittest.main()
