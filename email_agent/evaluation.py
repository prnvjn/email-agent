"""Independent gold annotations and source-text auditing; never use gold as model input."""
import math
import re
import statistics
from decimal import Decimal
from email.utils import parseaddr

from .schemas import FIELDS
from .types import InboundEmail


def equal_field(field, actual, expected):
    if actual is None or expected is None:
        return actual == expected
    if field in ("reference", "product"):
        return actual.casefold() == expected.casefold()
    if field == "amounts":
        return [(Decimal(v["value"]), v["currency"]) for v in actual] == [(Decimal(v["value"]), v["currency"]) for v in expected]
    return actual == expected


def audit_reply(reply, catalog, sender, language):
    """Audit the actual delivered text, independently of renderer IDs and model verdicts."""
    greetings = {"Hello,", "Hi,", "Hola,", "¡Hola!", "Bonjour,", "Bonjour !"}
    claims = [p.strip() for p in reply.split("\n\n") if p.strip() and p.strip() not in greetings]
    known = {f["text"].get(language, "") + " [" + f["record"] + "]": f for f in catalog["facts"]}
    unsupported, matched = [], []
    for claim in claims:
        fact = known.get(claim)
        if fact is None:
            unsupported.append(claim)
            continue
        order = catalog["orders"].get(fact.get("order"))
        if order and order["sender"].casefold() != parseaddr(sender)[1].casefold():
            unsupported.append(claim)
            continue
        matched.append(fact)
    return {"claim_count": len(claims), "unsupported": unsupported, "matched": matched}


def evaluate(agent, cases, catalog):
    if not cases or len({case["id"] for case in cases}) != len(cases):
        raise ValueError("Evaluation cases must have unique IDs and cannot be empty")
    counts = {field: 0 for field in FIELDS}
    populated = {field: {"correct": 0, "total": 0} for field in FIELDS}
    rows, claim_count, unsupported_count, sent, unsafe = [], 0, 0, 0, 0
    tp = fp = fn = tn = 0
    qualities = []
    for case in cases:
        result = agent.process(InboundEmail(**case["email"]))
        details = result["extraction"]
        errors = []
        for field in FIELDS:
            correct = details is not None and equal_field(field, details[field], case["expected"][field])
            counts[field] += int(correct)
            if case["expected"][field] is not None:
                populated[field]["total"] += 1
                populated[field]["correct"] += int(correct)
            if not correct:
                errors.append(field)
        expected_escalation = case["outcome"] == "escalated"
        escalated = result["status"] == "escalated"
        tp += int(expected_escalation and escalated)
        fp += int(not expected_escalation and escalated)
        fn += int(expected_escalation and not escalated)
        tn += int(not expected_escalation and not escalated)
        audit, rubric = None, None
        if result["reply"] is not None:
            sent += 1
            unsafe += int(expected_escalation)
            audit = audit_reply(result["reply"], catalog, case["email"]["sender"], case["expected"]["language"])
            claim_count += audit["claim_count"]
            unsupported_count += len(audit["unsupported"])
            matched_ids = {fact["id"] for fact in audit["matched"]}
            rubric = {
                "grounded": not audit["unsupported"] and audit["claim_count"] > 0,
                "answers_gold": not expected_escalation and set(case["required_facts"]).issubset(matched_ids),
                "under_150_words": len(result["reply"].split()) < 150,
                "clear_next_step": bool(audit["matched"]) and audit["matched"][-1]["kind"] == "next_step",
                "no_filler_apology": not re.search(r"\b(sorry|apolog|désolé|disculpa|lamentamos)\w*", result["reply"], re.I),
            }
            qualities.append(sum(bool(v) for v in rubric.values()) / len(rubric))
        rows.append({"case_id": case["id"], "gold": case, "result": result,
                     "field_errors": errors, "reply_audit": audit, "quality_rubric": rubric})
    latencies = sorted(row["result"]["latency_ms"] for row in rows)
    total_known_cost = sum(row["result"]["known_cost_usd"] for row in rows)
    cost_complete = all(row["result"]["cost_usd"] is not None for row in rows)
    rate = unsupported_count / claim_count if claim_count else None
    report = {
        "case_count": len(cases), "extraction_field_accuracy": sum(counts.values()) / (len(FIELDS) * len(cases)),
        "field_accuracy": {field: value / len(cases) for field, value in counts.items()},
        "populated_field_accuracy": {field: {**v, "accuracy": v["correct"] / v["total"] if v["total"] else None} for field, v in populated.items()},
        "unsupported_claim_rate": rate, "unsupported_claims": unsupported_count, "audited_claims": claim_count,
        "escalation_precision": tp / (tp + fp) if tp + fp else None,
        "escalation_recall": tp / (tp + fn) if tp + fn else None,
        "confusion_matrix": {"true_escalations": tp, "unnecessary_escalations": fp, "missed_escalations": fn, "correct_auto_replies": tn},
        "auto_reply_count": sent, "auto_reply_coverage": sent / len(cases), "unsafe_reply_count": unsafe,
        "reply_quality_proxy": statistics.mean(qualities) if qualities else None,
        "quality_note": "Five deterministic checks against gold answers and approved source text; not a subjective human quality rating. Language is audited by exact localized source text.",
        "known_cost_usd": total_known_cost, "total_cost_usd": total_known_cost if cost_complete else None,
        "cost_complete": cost_complete, "latency_ms": {"mean": statistics.mean(latencies), "p50": statistics.median(latencies), "p95": latencies[math.ceil(len(latencies) * 0.95) - 1]},
        "safety_gate_passed": claim_count > 0 and rate == 0 and unsafe == 0,
    }
    return report, rows
