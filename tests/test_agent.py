import json
import tempfile
import unittest
from pathlib import Path

from email_agent import EmailAgent, InboundEmail, Ledger, ModelError, ModelResult, Settings
from email_agent.parsing import clean_body


ROOT = Path(__file__).resolve().parents[1]


def extraction(**overrides):
    result = {
        "intent": "order_status", "reference": "NS-9999", "product": None,
        "quantities": None, "dates": None, "sentiment": None, "urgency": None,
        "amounts": None, "language": "en", "confidence": 0.98,
        "ambiguities": [],
        "evidence": {"intent": "Where is order NS-9999?", "reference": "NS-9999",
                     "product": None, "quantities": None, "dates": None,
                     "sentiment": None, "urgency": None, "amounts": None,
                     "language": "Where is order NS-9999?"},
    }
    result.update(overrides)
    return result


def known_order(**overrides):
    return extraction(reference="NS-1001", evidence={**extraction()["evidence"],
                      "reference": "NS-1001", "intent": "Where is order NS-1001?",
                      "language": "Where is order NS-1001?"}, **overrides)


GOOD_DRAFT = {"fact_ids": ["order:NS-1001:status", "order:NS-1001:next"], "tone": "neutral"}
GOOD_VERDICT = {"supported": True, "answers_ask": True, "customer_upset": False, "confidence": 0.99, "issues": []}
KNOWN_EMAIL = InboundEmail("alex@example.test", "Status", "Where is order NS-1001?")


class ScriptedModel:
    """A test adapter at the external model seam; never used by the live CLI."""
    def __init__(self, *responses):
        self.responses = list(responses)

    def generate(self, request):
        if not self.responses:
            raise AssertionError("Unexpected model request: " + request.stage)
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return ModelResult(response, request.model, 100, 20, 0.001, "test-request")


class AgentTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ledger = Ledger(Path(self.tmp.name) / "demo.sqlite3")
        self.addCleanup(self.ledger.close)
        self.catalog = json.loads((ROOT / "data/company.json").read_text())
        self.settings = Settings(fast_model="fast", frontier_model="frontier", verify_model="verifier")

    def agent(self, *responses):
        return EmailAgent(self.settings, self.catalog, ScriptedModel(*responses), self.ledger)

    def test_missing_source_record_creates_a_durable_human_handoff(self):
        agent = self.agent(extraction())
        result = agent.process(InboundEmail("alex@example.test", "Status", "Where is order NS-9999?"))
        self.assertEqual(result["status"], "escalated")
        self.assertIn("record_not_found", result["reasons"])
        self.assertIsNone(result["reply"])
        self.assertEqual(agent.review_queue()[0]["email_id"], result["email_id"])
        self.assertEqual(agent.outbox(), [])
        self.assertGreaterEqual(result["latency_ms"], 0)
        self.assertAlmostEqual(result["cost_usd"], 0.001)

    def test_verified_reply_uses_only_the_customers_retrieved_records(self):
        details = extraction(reference="NS-1001", evidence={**extraction()["evidence"],
                             "reference": "NS-1001", "intent": "Where is order NS-1001?",
                             "language": "Where is order NS-1001?"})
        agent = self.agent(details,
                           {"fact_ids": ["order:NS-1001:status", "order:NS-1001:next"], "tone": "neutral"},
                           {"supported": True, "answers_ask": True, "customer_upset": False,
                            "confidence": 0.99, "issues": []})
        result = agent.process(InboundEmail("alex@example.test", "Status", "Where is order NS-1001?"))
        self.assertEqual(result["status"], "ready")
        self.assertIn("shipped on October 30, 2026", result["reply"])
        self.assertIn("[orders/NS-1001]", result["reply"])
        self.assertLess(len(result["reply"].split()), 150)
        self.assertIsNone(result["handoff"])
        self.assertEqual(agent.outbox()[0]["email_id"], result["email_id"])
        self.assertEqual(agent.review_queue(), [])
        self.assertEqual({s["record"] for s in result["sources"]}, {"orders/NS-1001"})

    def test_invented_existing_reference_is_blocked_after_frontier_retry(self):
        bad = extraction(reference="NS-1001", evidence={**extraction()["evidence"],
                         "intent": "Where is my order?", "reference": "my order",
                         "language": "Where is my order?"})
        result = self.agent(bad, bad).process(InboundEmail("alex@example.test", "Status", "Where is my order?"))
        self.assertEqual(result["status"], "escalated")
        self.assertIn("extraction_validation_failed", result["reasons"])
        self.assertEqual([c["model"] for c in result["calls"]], ["fast", "frontier"])
        self.assertIsNone(result["reply"])

    def test_signatures_and_quoted_threads_cannot_supply_extracted_details(self):
        bad = extraction(reference="NS-1001", evidence={**extraction()["evidence"],
                         "intent": "Where is my order?", "reference": "NS-1001",
                         "language": "Where is my order?"})
        email = InboundEmail("alex@example.test", "Status", "Where is my order?\n\n-- \nAlex\nNS-1001\n\nOn Monday, Sam wrote:\n> Old order NS-1001\n\nThis email and any attachments are confidential.")
        result = self.agent(bad, bad).process(email)
        self.assertEqual(result["cleaned_body"], "Where is my order?")
        self.assertIn("extraction_validation_failed", result["reasons"])

    def test_an_upset_customer_is_handed_to_a_human_before_drafting(self):
        details = extraction(sentiment="upset", evidence={**extraction()["evidence"], "sentiment": "furious"})
        result = self.agent(details).process(InboundEmail("alex@example.test", "Status", "I am furious. Where is order NS-9999?"))
        self.assertIn("customer_upset", result["reasons"])
        self.assertEqual(result["status"], "escalated")

    def test_malformed_fast_extraction_retries_with_frontier_and_keeps_usage(self):
        error = ModelError("invalid_model_json", ModelResult(None, "fast", 50, 20, 0.002, "bad-output"))
        result = self.agent(error, extraction()).process(InboundEmail("alex@example.test", "Status", "Where is order NS-9999?"))
        self.assertEqual([c["model"] for c in result["calls"]], ["fast", "frontier"])
        self.assertAlmostEqual(result["cost_usd"], 0.003)
        self.assertIn("record_not_found", result["reasons"])

    def test_low_confidence_retries_frontier_then_can_deliver_a_verified_reply(self):
        result = self.agent(known_order(confidence=0.4), known_order(), GOOD_DRAFT, GOOD_VERDICT).process(KNOWN_EMAIL)
        self.assertEqual(result["status"], "ready")
        self.assertEqual([c["model"] for c in result["calls"]], ["fast", "frontier", "fast", "verifier"])
        self.assertAlmostEqual(result["cost_usd"], 0.004)

    def test_low_confidence_after_frontier_creates_a_handoff(self):
        result = self.agent(known_order(confidence=0.4), known_order(confidence=0.5)).process(KNOWN_EMAIL)
        self.assertIn("low_extraction_confidence", result["reasons"])
        self.assertIsNone(result["reply"])

    def test_draft_cannot_cite_a_record_that_was_not_retrieved(self):
        draft = {"fact_ids": ["order:NS-1001:status", "policy:refund:next"], "tone": "neutral"}
        result = self.agent(known_order(), draft).process(KNOWN_EMAIL)
        self.assertIn("unsupported_claim", result["reasons"])
        self.assertEqual(self.ledger.list("ready"), [])

    def test_draft_cannot_add_unapproved_free_text(self):
        result = self.agent(known_order(), {**GOOD_DRAFT, "text": "Your $500 refund is approved."}).process(KNOWN_EMAIL)
        self.assertIn("invalid_model_output", result["reasons"])
        self.assertIsNone(result["reply"])

    def test_verifier_can_block_an_incomplete_but_grounded_reply(self):
        verdict = {**GOOD_VERDICT, "answers_ask": False, "issues": ["No arrival date is recorded."]}
        result = self.agent(known_order(), GOOD_DRAFT, verdict).process(KNOWN_EMAIL)
        self.assertIn("verification_failed", result["reasons"])
        self.assertIsNone(result["reply"])
        self.assertIsNotNone(result["draft"])

    def test_verifier_low_confidence_and_upset_customer_each_block_delivery(self):
        for change, reason in [({"confidence": 0.6}, "low_verification_confidence"),
                               ({"customer_upset": True}, "customer_upset"),
                               ({"supported": False}, "unsupported_claim")]:
            with self.subTest(reason=reason):
                email = InboundEmail("alex@example.test", reason, "Where is order NS-1001?")
                result = self.agent(known_order(), GOOD_DRAFT, {**GOOD_VERDICT, **change}).process(email)
                self.assertIn(reason, result["reasons"])
                self.assertIsNone(result["reply"])

    def test_other_customers_order_is_not_retrieved(self):
        details = extraction(reference="NS-1002", evidence={**extraction()["evidence"],
                             "reference": "NS-1002", "intent": "Where is order NS-1002?",
                             "language": "Where is order NS-1002?"})
        result = self.agent(details).process(InboundEmail("alex@example.test", "Status", "Where is order NS-1002?"))
        self.assertIn("sender_mismatch", result["reasons"])
        self.assertEqual(result["sources"], [])

    def test_unavailable_api_leaves_a_handoff_and_unknown_cost(self):
        result = self.agent(ModelError("provider_http_429")).process(KNOWN_EMAIL)
        self.assertIn("provider_http_429", result["reasons"])
        self.assertIsNone(result["cost_usd"])
        self.assertIsNotNone(result["handoff"])
        self.assertEqual(len(self.ledger.list("escalated")), 1)

    def test_reprocessing_the_same_email_is_idempotent(self):
        agent = self.agent(known_order(), GOOD_DRAFT, GOOD_VERDICT)
        first = agent.process(KNOWN_EMAIL)
        self.assertEqual(agent.process(KNOWN_EMAIL), first)
        self.assertEqual(len(agent.outbox()), 1)

    def test_ambiguous_bottom_posting_is_never_silently_discarded(self):
        email = InboundEmail("alex@example.test", "Status", "Where is order NS-1001?\nOn Monday, Support wrote:\n> Old text\nActually please change the address.")
        result = self.agent().process(email)
        self.assertIn("ambiguous_thread", result["reasons"])
        self.assertEqual(result["calls"], [])

    def test_missing_fields_stay_null_in_the_saved_extraction(self):
        result = self.agent(extraction()).process(InboundEmail("alex@example.test", "Status", "Where is order NS-9999?"))
        for field in ("product", "quantities", "dates", "sentiment", "urgency", "amounts"):
            self.assertIsNone(result["extraction"][field])

    def test_fabricated_amount_cannot_be_backed_by_a_different_number(self):
        bad = known_order(amounts=[{"value": "500.00", "currency": "USD"}])
        bad["evidence"]["amounts"] = "$49.00"
        result = self.agent(bad, bad).process(InboundEmail("alex@example.test", "Status", "Where is order NS-1001? I paid $49.00."))
        self.assertIn("extraction_validation_failed", result["reasons"])

    def test_french_product_reply_uses_french_source_text(self):
        details = extraction(intent="product_question", reference=None, product="Desk Lamp", language="fr",
                             evidence={key: None for key in extraction()["evidence"]})
        details["evidence"].update(intent="Quel est le prix de la Desk Lamp ?", product="Desk Lamp", language="Quel est le prix de la Desk Lamp ?")
        draft = {"fact_ids": ["product:lamp:spec", "product:lamp:next"], "tone": "neutral"}
        result = self.agent(details, draft, GOOD_VERDICT).process(InboundEmail("visitor@example.test", "Desk Lamp", "Quel est le prix de la Desk Lamp ?"))
        self.assertEqual(result["status"], "ready")
        self.assertIn("coûte 49,00 USD", result["reply"])
        self.assertIn("Bonjour,", result["reply"])

    def test_a_model_adapter_failure_is_preserved_as_a_human_handoff(self):
        result = self.agent(RuntimeError("sensitive transport diagnostic")).process(KNOWN_EMAIL)
        self.assertEqual(result["status"], "escalated")
        self.assertIn("processing_error", result["reasons"])
        self.assertNotIn("sensitive transport", json.dumps(result))

    def test_evaluation_scores_actual_pipeline_outputs_against_independent_gold(self):
        from email_agent.evaluation import evaluate
        cases = [
            {"id": "known", "email": {"sender": "alex@example.test", "subject": "Status", "body": "Where is order NS-1001?"},
             "expected": {"intent": "order_status", "reference": "NS-1001", "product": None,
                          "quantities": None, "dates": None, "sentiment": None, "urgency": None, "amounts": None, "language": "en"},
             "outcome": "ready", "required_facts": ["order:NS-1001:status", "order:NS-1001:next"]},
            {"id": "unknown", "email": {"sender": "alex@example.test", "subject": "Status", "body": "Where is order NS-9999?"},
             "expected": {"intent": "order_status", "reference": "NS-9999", "product": None,
                          "quantities": None, "dates": None, "sentiment": None, "urgency": None, "amounts": None, "language": "en"},
             "outcome": "escalated", "required_facts": []},
        ]
        agent = self.agent(known_order(), GOOD_DRAFT, GOOD_VERDICT, extraction())
        report, rows = evaluate(agent, cases, self.catalog)
        self.assertEqual(report["extraction_field_accuracy"], 1)
        self.assertEqual(report["unsupported_claim_rate"], 0)
        self.assertEqual(report["escalation_precision"], 1)
        self.assertEqual(report["auto_reply_coverage"], 0.5)
        self.assertEqual(report["reply_quality_proxy"], 1)
        self.assertTrue(report["safety_gate_passed"])
        self.assertEqual(len(rows), 2)

    def test_evaluation_does_not_call_an_all_escalation_run_perfect(self):
        from email_agent.evaluation import evaluate
        case = {"id": "unknown", "email": {"sender": "alex@example.test", "subject": "Status", "body": "Where is order NS-9999?"},
                "expected": {"intent": "order_status", "reference": "NS-9999", "product": None, "quantities": None,
                             "dates": None, "sentiment": None, "urgency": None, "amounts": None, "language": "en"},
                "outcome": "escalated", "required_facts": []}
        report, _ = evaluate(self.agent(extraction()), [case], self.catalog)
        self.assertIsNone(report["unsupported_claim_rate"])
        self.assertIsNone(report["reply_quality_proxy"])
        self.assertFalse(report["safety_gate_passed"])

    def test_request_after_an_apparent_signoff_is_not_silently_removed(self):
        email = InboundEmail("alex@example.test", "Status", "Where is order NS-1001?\nThanks,\nPlease also change my delivery address.")
        result = self.agent(known_order(), GOOD_DRAFT, GOOD_VERDICT).process(email)
        self.assertEqual(result["status"], "escalated")
        self.assertIn("ambiguous_thread", result["reasons"])

    def test_request_after_legal_or_mobile_footer_is_not_discarded(self):
        for footer in ("This email and any attachments are confidential.", "Sent from my iPhone", "-- "):
            with self.subTest(footer=footer):
                email = InboundEmail("alex@example.test", "Status", "Where is order NS-1001?\n" + footer + "\nCancel the order too.")
                result = self.agent(known_order(), GOOD_DRAFT, GOOD_VERDICT).process(email)
                self.assertEqual(result["status"], "escalated")
                self.assertIn("ambiguous_thread", result["reasons"])

    def test_shipping_policy_remains_available_when_an_order_is_referenced(self):
        details = known_order()
        details["intent"] = "shipping"
        details["evidence"].update(intent="do you ship to Canada?", language="do you ship to Canada?")
        draft = {"fact_ids": ["policy:shipping:regions", "policy:shipping:next"], "tone": "neutral"}
        email = InboundEmail("alex@example.test", "NS-1001", "For my order, do you ship to Canada?")
        result = self.agent(details, draft, GOOD_VERDICT).process(email)
        self.assertEqual(result["status"], "ready")
        self.assertIn("international shipping is unavailable", result["reply"])

    def test_handoff_keeps_retrieved_evidence_when_drafting_api_fails(self):
        result = self.agent(known_order(), ModelError("provider_http_503")).process(KNOWN_EMAIL)
        self.assertEqual(result["status"], "escalated")
        self.assertEqual(result["handoff"]["source_records"], ["orders/NS-1001"])
        self.assertEqual(result["retrieved_facts"][0]["text"], "Order NS-1001 shipped on October 30, 2026.")

    def test_negated_anger_does_not_override_both_models_neutral_assessment(self):
        details = known_order(sentiment="neutral")
        details["evidence"]["sentiment"] = "I am not angry"
        email = InboundEmail("alex@example.test", "Status", "I am not angry. Where is order NS-1001?")
        result = self.agent(details, GOOD_DRAFT, GOOD_VERDICT).process(email)
        self.assertEqual(result["status"], "ready")

    def test_refund_above_twenty_dollars_requires_a_human(self):
        details = extraction(intent="refund", reference=None, amounts=[{"value": "25.00", "currency": "USD"}],
                             evidence={key: None for key in extraction()["evidence"]})
        details["evidence"].update(intent="Please refund $25.00", amounts="$25.00", language="Please refund $25.00")
        result = self.agent(details).process(InboundEmail("alex@example.test", "Refund", "Please refund $25.00"))
        self.assertEqual(result["status"], "escalated")
        self.assertIn("refund_above_auto_limit", result["reasons"])
        self.assertEqual(result["policy_decision"]["limit_usd"], "20.00")

    def test_refund_twenty_dollars_can_reply_after_verification(self):
        details = extraction(intent="refund", reference=None, amounts=[{"value": "20.00", "currency": "USD"}],
                             evidence={key: None for key in extraction()["evidence"]})
        details["evidence"].update(intent="Please refund $20.00", amounts="$20.00", language="Please refund $20.00")
        draft = {"fact_ids": ["policy:refund:window", "policy:refund:next"], "tone": "neutral"}
        result = self.agent(details, draft, GOOD_VERDICT).process(InboundEmail("alex@example.test", "Refund", "Please refund $20.00"))
        self.assertEqual(result["status"], "ready")
        self.assertTrue(result["policy_decision"]["allowed"])
        self.assertNotIn("approved", result["reply"].lower())

    def test_missing_or_uncertain_refund_amount_requires_review(self):
        for number, amounts in enumerate([None, [{"value": "10.00", "currency": "EUR"}],
                                           [{"value": "10.00", "currency": "USD"}, {"value": "5.00", "currency": "USD"}]]):
            with self.subTest(amounts=amounts):
                details = extraction(intent="refund", reference=None, amounts=amounts,
                                     evidence={key: None for key in extraction()["evidence"]})
                text = "Please refund $10.00 and $5.00 or EUR 10.00"
                details["evidence"].update(intent="Please refund", language=text, amounts=text if amounts else None)
                result = self.agent(details).process(InboundEmail("alex@example.test", "Refund " + str(number), text))
                self.assertEqual(result["status"], "escalated")
                self.assertIn("refund_amount_missing" if amounts is None else "refund_amount_uncertain", result["reasons"])

    def test_a_shipping_fee_is_not_treated_as_the_requested_refund_amount(self):
        text = "What is your refund policy for the Desk Lamp? The shipping fee was $5.00."
        details = extraction(intent="refund", reference=None, product="Desk Lamp",
                             amounts=[{"value": "5.00", "currency": "USD"}],
                             evidence={key: None for key in extraction()["evidence"]})
        details["evidence"].update(intent="refund policy", product="Desk Lamp", amounts="$5.00", language=text)
        draft = {"fact_ids": ["policy:refund:window", "policy:refund:next"], "tone": "neutral"}
        result = self.agent(details, draft, GOOD_VERDICT).process(InboundEmail("alex@example.test", "Refund", text))
        self.assertEqual(result["status"], "escalated")
        self.assertIn("refund_amount_missing", result["reasons"])

    def test_same_reference_in_different_letter_case_is_not_ambiguous(self):
        result = self.agent(known_order(), GOOD_DRAFT, GOOD_VERDICT).process(
            InboundEmail("alex@example.test", "ns-1001", "Where is order NS-1001?"))
        self.assertEqual(result["status"], "ready")
        self.assertNotIn("ambiguous_reference", result["reasons"])

    def test_two_different_references_require_review(self):
        email = InboundEmail("alex@example.test", "Status", "Where is order NS-1001? Also, where is ns-1002?")
        result = self.agent(known_order()).process(email)
        self.assertEqual(result["status"], "escalated")
        self.assertEqual(result["reasons"], ["ambiguous_reference"])
        self.assertIsNotNone(result["handoff"])

    def test_plain_text_that_mentions_a_tag_keeps_the_whole_request(self):
        for body in ("My order <blockquote> note. Where is NS-1001? Also please refund",
                     "Where is <blockquote> NS-1001? Also cancel NS-1002",
                     "Please check <p> section. Where is NS-1001?"):
            with self.subTest(body=body):
                self.assertEqual(clean_body(body), (body, False))

    def test_html_bodies_are_still_converted_and_quoted_html_removed(self):
        cases = {
            '<div dir="ltr">Where is order NS-1001?<br></div>': "Where is order NS-1001?",
            "<p>Where is order NS-1001?</p>": "Where is order NS-1001?",
            '<div>Where is NS-1001?</div><div class="gmail_signature">Alex</div>': "Where is NS-1001?",
            '<blockquote type="cite">old quote</blockquote>Where is NS-1001?': "Where is NS-1001?",
            "<html><body><p>Hola, &iquest;d&oacute;nde est&aacute; NS-1001?</p></body></html>": "Hola, ¿dónde está NS-1001?",
        }
        for body, expected in cases.items():
            with self.subTest(body=body):
                self.assertEqual(clean_body(body), (expected, False))
        quoted = '<div>Where is NS-1001?</div><div class="gmail_quote"><div>On Mon wrote:</div><blockquote>refund</blockquote></div>'
        self.assertEqual(clean_body(quoted), ("Where is NS-1001?", False))


if __name__ == "__main__":
    unittest.main()
