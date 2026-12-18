import hashlib
import json
import re
import time
from dataclasses import asdict
from decimal import Decimal

from . import prompts
from .extraction import check_evidence
from .parsing import clean_body
from .rules import explicit_refund_usd
from .schemas import DRAFT, EXTRACTION, VERIFICATION, validate
from .types import InvalidData, ModelError, ModelRequest


class Blocked(Exception):
    pass


class EmailAgent:
    def __init__(self, settings, catalog, model, ledger):
        self.settings, self.catalog, self.model, self.ledger = settings, catalog, model, ledger

    def process(self, email, *, source_id=None):
        started = time.monotonic()
        original = asdict(email)
        identity = original if source_id is None else {
            "email": original, "source_id": source_id, "settings": asdict(self.settings),
            "catalog_digest": hashlib.sha256(json.dumps(self.catalog, sort_keys=True, ensure_ascii=False).encode()).hexdigest(),
        }
        email_id = hashlib.sha256(json.dumps(identity, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
        with self.ledger.transaction():
            existing = self.ledger.get(email_id)
            if existing:
                return existing
            result = {"email_id": email_id, "status": "escalated", "email": original,
                      "extraction": None, "reply": None, "reasons": [], "handoff": None,
                      "sources": [], "retrieved_facts": [], "calls": [], "draft": None, "verification": None}
            try:
                cleaned, ambiguous = clean_body(email.body)
                result["cleaned_body"] = cleaned
                if ambiguous:
                    raise Blocked("ambiguous_thread")
                current = {"subject": email.subject, "body": cleaned}
                details = self._extract(result, current)
                result["extraction"] = details
                if details["sentiment"] == "upset":
                    raise Blocked("customer_upset")
                if details["ambiguities"]:
                    raise Blocked("ambiguous_request")
                if len(set(re.findall(r"\bNS-\d+\b", email.subject + "\n" + cleaned, re.I))) > 1:
                    raise Blocked("ambiguous_reference")
                if details["intent"] == "refund":
                    amounts = details["amounts"]
                    if not amounts:
                        raise Blocked("refund_amount_missing")
                    if len(amounts) != 1 or amounts[0]["currency"] != "USD":
                        raise Blocked("refund_amount_uncertain")
                    amount = Decimal(amounts[0]["value"])
                    requested = explicit_refund_usd(current["subject"] + "\n" + current["body"])
                    if not requested:
                        raise Blocked("refund_amount_missing")
                    if len(requested) != 1 or amount not in requested:
                        raise Blocked("refund_amount_uncertain")
                    # Any other dollar amount in the email (for example "refund $15 and $45") makes the request ambiguous.
                    named = {Decimal(v.replace(",", ".")) for v in re.findall(
                        r"\$\s*(\d+(?:[.,]\d{1,2})?)|\bUSD\s*(\d+(?:[.,]\d{1,2})?)|(\d+(?:[.,]\d{1,2})?)\s*USD\b",
                        current["subject"] + "\n" + current["body"], re.I) for v in v if v}
                    if len(named) > 1 or named - {amount}:
                        raise Blocked("refund_amount_uncertain")
                    limit = Decimal(self.settings.refund_handoff_above_usd)
                    result["policy_decision"] = {"rule": "refund_limit", "amount_usd": format(amount, ".2f"),
                                                 "limit_usd": format(limit, ".2f"), "allowed": amount <= limit}
                    if amount > limit:
                        raise Blocked("refund_above_auto_limit")
                facts = self._retrieve(details, email.sender)
                result["retrieved_facts"] = facts
                draft = self._call(result, "draft", self.settings.fast_model, prompts.DRAFT,
                                   {"email": current, "extraction": details, "facts": facts}, DRAFT)
                reply, selected = self._render(draft, facts, details["language"])
                result["draft"], result["sources"] = reply, selected
                verification = self._call(result, "verify", self.settings.verify_model, prompts.VERIFY,
                                          {"email": current, "original_email": original,
                                           "extraction": details, "facts": facts, "draft": reply,
                                           "business_rules": {"refund_limit_usd": self.settings.refund_handoff_above_usd,
                                                              "decision": result.get("policy_decision")}}, VERIFICATION)
                result["verification"] = verification
                if not verification["supported"]:
                    raise Blocked("unsupported_claim")
                if verification["customer_upset"]:
                    raise Blocked("customer_upset")
                if not verification["answers_ask"] or verification["issues"]:
                    raise Blocked("verification_failed")
                if verification["confidence"] < self.settings.verification_threshold:
                    raise Blocked("low_verification_confidence")
                result["status"], result["reply"] = "ready", reply
            except Blocked as exc:
                result["reasons"].append(str(exc))
            except InvalidData:
                result["reasons"].append("invalid_model_output")
            except ModelError as exc:
                result["reasons"].append(exc.code)
            except Exception:
                # Preserve the handoff even if a custom adapter or retrieval code fails.
                # Do not persist exception messages: they may contain secrets or provider bodies.
                result["reasons"].append("processing_error")
            if result["status"] == "escalated":
                result["handoff"] = {"summary": email.subject + ": " + email.body[:500],
                                     "reasons": result["reasons"], "extraction": result["extraction"],
                                     "source_records": sorted({s["record"] for s in result["retrieved_facts"]}),
                                     "evidence": result["retrieved_facts"],
                                     "next_step": "A support agent must review the original email, evidence, and blocked draft before replying."}
            costs = [c["cost_usd"] for c in result["calls"]]
            result["cost_usd"] = sum(costs) if all(c is not None for c in costs) else None
            result["known_cost_usd"] = sum(c for c in costs if c is not None)
            result["latency_ms"] = (time.monotonic() - started) * 1000
            self.ledger.save(result)
            return result

    def _call(self, result, stage, model, system, payload, schema):
        started = time.monotonic()
        request = ModelRequest(stage, model, system, payload, schema)
        try:
            generation = self.model.generate(request)
        except ModelError as exc:
            usage = asdict(exc.usage) if exc.usage else {"model": model, "input_tokens": None, "output_tokens": None, "cost_usd": None, "request_id": None}
            usage.pop("data", None)
            result["calls"].append({"stage": stage, **usage, "error": exc.code, "latency_ms": (time.monotonic() - started) * 1000})
            raise
        except Exception:
            result["calls"].append({"stage": stage, "model": model, "input_tokens": None,
                                    "output_tokens": None, "cost_usd": None, "request_id": None,
                                    "error": "adapter_error", "latency_ms": (time.monotonic() - started) * 1000})
            raise
        usage = {k: v for k, v in asdict(generation).items() if k != "data"}
        result["calls"].append({"stage": stage, **usage, "latency_ms": (time.monotonic() - started) * 1000})
        try:
            validate(generation.data, schema)
        except InvalidData:
            result["calls"][-1]["error"] = "schema_validation_failed"
            raise
        return generation.data

    def _extract(self, result, current):
        for model in (self.settings.fast_model, self.settings.frontier_model):
            try:
                details = self._call(result, "extract", model, prompts.EXTRACT, current, EXTRACTION)
                check_evidence(details, current)
            except InvalidData:
                result["calls"][-1]["error"] = "extraction_validation_failed"
                continue
            except ModelError as exc:
                if exc.code not in ("invalid_model_json", "incomplete_model_output"):
                    raise
                continue
            result["extraction"] = details
            if details["confidence"] >= self.settings.extraction_threshold:
                return details
            result["calls"][-1]["error"] = "low_extraction_confidence"
        if result["extraction"] is not None:
            raise Blocked("low_extraction_confidence")
        raise Blocked("extraction_validation_failed")

    def _retrieve(self, details, sender):
        intent, reference, language = details["intent"], details["reference"], details["language"]
        if intent is None:
            raise Blocked("unmapped_intent")
        if language not in self.catalog["languages"]:
            raise Blocked("unsupported_language")
        order_id = None
        if reference:
            matches = [(oid, order) for oid, order in self.catalog["orders"].items()
                       if reference.casefold() in (oid.casefold(), order["account"].casefold())]
            if not matches:
                raise Blocked("record_not_found")
            if len(matches) != 1:
                raise Blocked("ambiguous_reference")
            order_id, order = matches[0]
            if order["sender"].casefold() != sender.casefold():
                raise Blocked("sender_mismatch")
        if intent == "order_status" and not order_id:
            raise Blocked("missing_reference")
        facts = []
        for fact in self.catalog["facts"]:
            if intent not in fact["intents"]:
                continue
            if "order" in fact and fact["order"] != order_id:
                continue
            if intent == "product_question":
                if not details["product"] or fact.get("product", "").casefold() != details["product"].casefold():
                    continue
            facts.append({"id": fact["id"], "record": fact["record"], "kind": fact["kind"], "text": fact["text"][language]})
        if not facts:
            raise Blocked("facts_unavailable")
        return facts

    def _render(self, draft, facts, language):
        lookup = {fact["id"]: fact for fact in facts}
        ids = draft["fact_ids"]
        if len(ids) > 6 or len(set(ids)) != len(ids) or any(i not in lookup for i in ids):
            raise Blocked("unsupported_claim")
        selected = [lookup[i] for i in ids]
        if selected[-1]["kind"] != "next_step" or sum(f["kind"] == "next_step" for f in selected) != 1:
            raise Blocked("missing_next_step")
        if not any(f["kind"] == "answer" for f in selected):
            raise Blocked("missing_answer")
        greetings = {"en": {"neutral": "Hello,", "warm": "Hi,", "brief": ""},
                     "es": {"neutral": "Hola,", "warm": "¡Hola!", "brief": ""},
                     "fr": {"neutral": "Bonjour,", "warm": "Bonjour !", "brief": ""}}
        greeting = greetings[language][draft["tone"]]
        lines = [greeting] if greeting else []
        lines.extend(f["text"] + " [" + f["record"] + "]" for f in selected)
        reply = "\n\n".join(lines)
        if len(reply.split()) >= 150:
            raise Blocked("reply_too_long")
        return reply, selected

    def review_queue(self):
        return self.ledger.list("escalated")

    def outbox(self):
        return self.ledger.list("ready")
