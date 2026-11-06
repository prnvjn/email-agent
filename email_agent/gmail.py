"""Explicitly scoped Gmail demo ingestion and threaded draft creation."""
import base64
import hashlib
import re
from copy import deepcopy
from contextlib import nullcontext
from email import policy
from email.message import EmailMessage
from email.parser import BytesParser
from email.utils import getaddresses

from .types import InboundEmail
from .engine import EmailAgent
from .subjects import SEARCH_OVERLAP_MS, matches_demo_subject, subject_search


class GmailError(Exception):
    """Safe code only: never include OAuth credentials or HTTP response bodies."""
    pass


class MailReview(Exception):
    pass


def address(value):
    if not isinstance(value, str) or "\r" in value or "\n" in value:
        raise ValueError("Expected one email address")
    found = getaddresses([value])
    if len(found) != 1 or not re.fullmatch(r"[^\s@<>]+@[^\s@<>]+\.[^\s@<>]+", found[0][1]):
        raise ValueError("Expected one email address")
    return found[0][1].casefold()


def read_message(response, *, customer_email, subject_prefix):
    raw = response.get("raw", "")
    if not isinstance(raw, str) or len(raw) > 2_000_000:
        raise MailReview("invalid_or_oversized_message")
    try:
        decoded = base64.b64decode(raw + "=" * (-len(raw) % 4), altchars=b"-_", validate=True)
        message = BytesParser(policy=policy.default).parsebytes(decoded)
    except (ValueError, TypeError):
        raise MailReview("invalid_mime_message") from None
    subjects = message.get_all("Subject", [])
    if len(subjects) == 1 and not matches_demo_subject(str(subjects[0]), subject_prefix):
        raise MailReview("outside_demo_subject")
    for name in ("From", "Subject", "Message-ID", "Reply-To", "Auto-Submitted"):
        if len(message.get_all(name, [])) > 1:
            raise MailReview("ambiguous_message_headers")
    if message.defects:
        raise MailReview("invalid_mime_message")
    try:
        sender = address(str(message.get("From", "")))
    except ValueError:
        raise MailReview("invalid_sender") from None
    subject = str(message.get("Subject", ""))
    if not matches_demo_subject(subject, subject_prefix):
        raise MailReview("outside_demo_subject")
    if customer_email is not None and sender != customer_email:
        raise MailReview("outside_demo_sender")
    if message.get("Auto-Submitted", "no").casefold() != "no" or message.get("List-Id") or message.get("Precedence", "").casefold() in ("bulk", "list", "junk"):
        raise MailReview("automated_message")
    if any(part.get_content_disposition() == "attachment" or part.get_filename() for part in message.walk()):
        raise MailReview("attachment_requires_review")
    def body_count(part):
        if part.is_multipart():
            counts = [body_count(child) for child in part.iter_parts()]
            # Alternatives represent the same logical body; mixed/related text
            # parts can carry distinct asks and must not be silently discarded.
            return max(counts, default=0) if part.get_content_type() == "multipart/alternative" else sum(counts)
        return int(part.get_content_type() in ("text/plain", "text/html"))
    if body_count(message) > 1:
        raise MailReview("ambiguous_mime_body")
    body_part = message.get_body(preferencelist=("plain", "html"))
    if body_part is None:
        raise MailReview("unsupported_message_body")
    try:
        body = body_part.get_content()
    except (UnicodeError, LookupError):
        raise MailReview("invalid_message_encoding") from None
    if any(part.defects for part in message.walk()):
        raise MailReview("invalid_mime_message")
    if not isinstance(body, str) or len(body) > 100_000:
        raise MailReview("invalid_or_oversized_message")
    parent_id = str(message.get("Message-ID", ""))
    if not re.fullmatch(r"<[^\s<>]+@[^\s<>]+>", parent_id):
        raise MailReview("missing_or_invalid_message_id")
    if message.get("Reply-To"):
        try:
            if address(str(message["Reply-To"])) != sender:
                raise MailReview("reply_to_mismatch")
        except ValueError:
            raise MailReview("reply_to_mismatch") from None
    return message, InboundEmail(sender, subject, body)


def draft_payload(message, reply, mailbox, recipient, thread_id, marker):
    draft = EmailMessage()
    draft["From"], draft["To"] = mailbox, recipient
    draft["Subject"] = str(message["Subject"])
    draft["In-Reply-To"] = str(message["Message-ID"])
    references = re.findall(r"<[^\s<>]+@[^\s<>]+>", str(message.get("References", "")))
    draft["References"] = " ".join(dict.fromkeys([*references, str(message["Message-ID"])]))
    draft["Message-ID"] = "<northstar-demo-" + marker + "@demo.invalid>"
    draft["Auto-Submitted"] = "auto-generated"
    draft.set_content(reply)
    return {"message": {"threadId": thread_id, "raw": base64.urlsafe_b64encode(draft.as_bytes()).decode()}}


class GmailDemo:
    def __init__(self, api, agent, ledger, *, customer_email=None, any_sender=False, subject_prefix="[Northstar Demo]",
                 delivery_mode="draft", can_send=None, received_after_ms=None, delivery_guard=None, scan_after_ms=None):
        self.api, self.agent, self.ledger = api, agent, ledger
        if type(any_sender) is not bool:
            raise ValueError("any_sender must be a boolean")
        if any_sender and (customer_email is not None or agent.catalog.get("demo_mode") != "fictional_any_sender"):
            raise ValueError("Any-sender mode requires an explicitly marked fictional demo catalog and no sender restriction")
        self.any_sender = any_sender
        if delivery_mode not in ("draft", "send"):
            raise ValueError("Delivery mode must be draft or send")
        self.delivery_mode = delivery_mode
        self.can_send = can_send or (lambda: True)
        self.delivery_guard = delivery_guard or (lambda: nullcontext())
        self.received_after_ms = received_after_ms
        self.scan_after_ms = scan_after_ms if scan_after_ms is not None else received_after_ms
        self.scan_complete = False
        self.customer_email = None if any_sender else address(customer_email)
        if not subject_prefix or len(subject_prefix) > 100 or any(c in subject_prefix for c in "\r\n"):
            raise ValueError("A short demo subject prefix is required")
        self.subject_prefix = subject_prefix

    def process(self, message_id):
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,200}", message_id):
            raise ValueError("Invalid Gmail message ID")
        mailbox = address(self.api.profile()["emailAddress"])
        state = {"mailbox": mailbox, "message_id": message_id, "thread_id": None,
                 "status": "processing", "draft_id": None, "pipeline_email_id": None,
                 "sent_message_id": None, "delivery_mode": self.delivery_mode, "reasons": [], "handoff": None}
        if not self.ledger.claim_delivery(mailbox, message_id, state, retry_paused=self.delivery_mode == "send"):
            return self.ledger.get_delivery(mailbox, message_id)
        draft_started = False
        try:
            response = self.api.get_message(message_id)
            if response.get("id") != message_id:
                raise MailReview("message_id_mismatch")
            if self.received_after_ms is not None and int(response.get("internalDate", 0)) < self.received_after_ms:
                raise MailReview("before_activation")
            if "INBOX" not in response.get("labelIds", []) or "DRAFT" in response.get("labelIds", []):
                raise MailReview("outside_demo_inbox")
            message, email = read_message(response, customer_email=self.customer_email, subject_prefix=self.subject_prefix)
            state.update(sender=email.sender, subject=email.subject)
            if self.delivery_mode == "send" and email.sender == mailbox:
                raise MailReview("self_reply_blocked")
            thread_id = response.get("threadId", "")
            if not re.fullmatch(r"[A-Za-z0-9_-]{1,200}", thread_id):
                raise MailReview("invalid_thread_id")
            state["thread_id"] = thread_id
            self.ledger.save_delivery(state)
            agent = self.agent
            if self.any_sender:
                # Only the explicitly marked fictional fixture is remapped. The
                # core agent still enforces sender ownership on every record.
                catalog = deepcopy(self.agent.catalog)
                for order in catalog["orders"].values():
                    order["sender"] = email.sender
                agent = EmailAgent(self.agent.settings, catalog, self.agent.model, self.ledger)
            result = agent.process(email, source_id="gmail:" + mailbox + ":" + message_id)
            state["pipeline_email_id"] = result["email_id"]
            if result["status"] != "ready":
                state.update(status="human_review", reasons=result["reasons"], handoff=result["handoff"])
            else:
                marker = hashlib.sha256((mailbox + ":" + message_id).encode()).hexdigest()[:32]
                payload = draft_payload(message, result["reply"], mailbox, email.sender, thread_id, marker)
                if self.delivery_mode == "send" and not self.can_send():
                    state.update(status="paused", reasons=["agent_paused_before_send"])
                    self.ledger.save_delivery(state)
                    return state
                # Persist before the remote write. A crash or uncertain response must
                # never cause a second automatic draft creation on the next run.
                with self.delivery_guard():
                    state["status"] = "send_pending" if self.delivery_mode == "send" else "draft_pending"
                    self.ledger.save_delivery(state)
                    if self.delivery_mode == "send" and not self.can_send():
                        state.update(status="paused", reasons=["agent_paused_before_send"])
                        self.ledger.save_delivery(state)
                        return state
                    draft_started = True
                    receipt = self.api.send_message(payload["message"]) if self.delivery_mode == "send" else self.api.create_draft(payload)
                if not isinstance(receipt.get("id"), str) or not receipt["id"]:
                    raise GmailError("invalid_draft_response")
                if self.delivery_mode == "send":
                    state.update(status="sent", sent_message_id=receipt["id"])
                else:
                    state.update(status="draft_created", draft_id=receipt["id"])
        except MailReview as exc:
            skipped = str(exc) in ("outside_demo_inbox", "outside_demo_subject", "outside_demo_sender", "automated_message", "before_activation", "self_reply_blocked")
            state.update(status="skipped" if skipped else "human_review", reasons=[str(exc)])
        except Exception:
            reason = ("send_uncertain" if self.delivery_mode == "send" else "draft_creation_uncertain") if draft_started else "gmail_processing_failed"
            state.update(status=("send_uncertain" if self.delivery_mode == "send" else "draft_uncertain") if draft_started else "human_review", reasons=[reason])
        if state["status"] in ("human_review", "draft_uncertain", "send_uncertain") and state["handoff"] is None:
            state["handoff"] = {"summary": "Review Gmail message " + message_id,
                                "reasons": state["reasons"],
                                "next_step": "Inspect the Gmail thread and local evidence. Check Sent and Drafts for uncertain delivery; never blindly retry a send."}
        self.ledger.save_delivery(state)
        return state

    def run_once(self, limit=5):
        if type(limit) is not int or not 1 <= limit <= 20:
            raise ValueError("Demo batch size must be between 1 and 20")
        # The local prefix and exact-sender checks above remain authoritative;
        # Gmail search tokenization can match more broadly than this expression.
        query = 'in:inbox ' + subject_search(self.subject_prefix)
        if self.customer_email is not None:
            query += ' from:' + self.customer_email
        if self.scan_after_ms is not None:
            floor = self.received_after_ms or 0
            search_after = max(floor, self.scan_after_ms - SEARCH_OVERLAP_MS)
            query += ' after:' + str(max(0, search_after // 1000 - 1))
        mailbox = address(self.api.profile()["emailAddress"])
        results = []
        self.scan_complete = False
        for item in self.api.list_messages(query, None):
            if self.delivery_mode == "send" and not self.can_send():
                break
            previous = self.ledger.get_delivery(mailbox, item["id"])
            if previous and previous["status"] != "paused":
                continue
            results.append(self.process(item["id"]))
            if len(results) >= limit:
                break
        else:
            self.scan_complete = True
        return results
