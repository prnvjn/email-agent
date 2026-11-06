# Northstar Goods email agent

A fictional customer-support demo using real model APIs and local source records. The default CLI saves replies locally; the optional Gmail mode can create real drafts or automatically send verified replies. Python 3.9+; Google OAuth is an optional dependency. Run the commands below from this checkout.

For a real Gmail screen recording, see [GMAIL_DEMO.md](GMAIL_DEMO.md). The optional Gmail adapter reads explicitly tagged demo emails, creates threaded reply drafts, and keeps human handoffs locally. It requires Google's OAuth libraries and your local Google sign-in.

## Active Gmail agent and dashboard

After Gmail authorization, configure the fictional demo for any sender and the requested subject prefix, then start the live monitor:

```sh
.venv/bin/python -m email_agent gmail init --any-sender --subject-prefix nordstar --force
.venv/bin/python -m email_agent dashboard --send
```

Open **http://127.0.0.1:8765**. The agent checks Gmail every 5 seconds and sends eligible replies in the original thread. Newly received Inbox emails whose subjects contain the whole word `nordstar` or `northstar` are eligible, case insensitive. `[Northstar Demo]`, `Re:` and `Fwd:` work too. Custom subject tags retain prefix matching, with reply/forward prefixes accepted. Any-sender mode is limited to an explicitly marked fictional catalog; it remaps sample orders per sender without changing real customer authorization rules. Existing drafts are not automatically sent.

The server prints JSON telemetry to its terminal and saves it to `runtime/gmail/agent.jsonl`. Follow it from another terminal with `tail -f runtime/gmail/agent.jsonl`. Events include every poll, completed model calls and their token usage/cost/latency, send or review decisions, and errors. Unknown provider costs remain `null`.

The send gates are extraction confidence ≥0.90, independent verification confidence ≥0.95, supported facts, a permitted next step, and no upset customer. Refunds additionally require one explicitly requested USD refund amount: **above $20 → human review; $20 or below → eligible for a verified policy reply**. A price or shipping fee is not a refund amount. Unknown wording, absent amounts, multiple amounts, and unknown currencies receive review. Confidence values are model self-reports, not benchmark accuracy. These messages never approve or execute a refund.

The dashboard shows decisions, replies, evidence, model scores, cost, latency, and human handoffs. Pause stops new sends; it may wait for an already admitted send to finish before acknowledging. Resume continues held work. “Mark handled” records that a human reviewed a case; it does not send a reply. Without `--send`, the monitor uses draft mode. Stop the process with Ctrl+C. Keep the computer awake and the process running for continuous local operation.

Logs: `runtime/gmail/agent.jsonl` contains timestamped agent events; `runtime/email.sqlite3` contains complete message/pipeline records; `runtime/gmail/agent-state.json` stores monitor state and the incremental inbox cursor. Never automatically retry `send_uncertain` or `send_pending`: inspect Gmail Sent and the conversation first. The local server binds only to loopback and protects control actions with host/origin checks and a per-process control token.

## Run it

1. Copy `.env.example` to `.env`, then enter your OpenRouter key locally. `.env` is ignored by Git. Environment variables take precedence over that file.
2. Check configuration and process an email:

```sh
python3 -m email_agent check
python3 -m email_agent run examples/status.json
python3 -m email_agent run examples/escalation.json
python3 -m email_agent outbox
python3 -m email_agent review
```

You can also pipe a JSON object containing exactly `sender`, `subject`, and `body` into `python3 -m email_agent run -`. Each command processes one email. A result is `ready` (saved in the local outbox) or `escalated` (saved for a human, with no deliverable reply). No real emails are sent and no orders or payments are modified.

`runtime/email.sqlite3` stores the original input, cleaned body, extraction, source citations, blocked draft, verifier result, handoff, and per-call cost and latency. The database is private to its owner. Identical inputs return the saved result without repeating model calls. To deliberately reprocess after changing records or prompts, use a fresh `--database` path; evaluations always use a fresh database.

```sh
python3 -m email_agent --database runtime/another-run.sqlite3 run examples/status.json
```

## Models and providers

Edit `config.json`; model names do not appear in the pipeline code. The supplied OpenRouter configuration uses:

| Role | Model | Purpose |
| --- | --- | --- |
| Fast | `google/gemma-4-31b-it` | Extraction and reply composition |
| Frontier | `moonshotai/kimi-k3` | Retry invalid or low-confidence extraction |
| Verify | `openai/gpt-6.1-sol` | Separate review of evidence and the complete customer ask |

All three roles are configurable. Choose a genuinely more capable model for `frontier`; the application requires its ID to differ from `fast`, but cannot determine model quality from its name. The configured model IDs are listed on OpenRouter: [Gemma 4 31B](https://openrouter.ai/google/gemma-4-31b-it), [Kimi K3](https://openrouter.ai/moonshotai/kimi-k3), [GPT-6.1 Sol](https://openrouter.ai/openai/gpt-6.1-sol). These defaults are starting points, not measured recommendations for this dataset.

For another Chat Completions-compatible service, change `provider.base_url`, `api_key_env`, and all three model IDs. HTTPS is required except for local endpoints. `output_mode` accepts `json_schema`, `json_object`, or `prompt`; application validation runs in every mode. OpenRouter requests require providers to support the requested parameters, following its [structured output](https://openrouter.ai/docs/guides/features/structured-outputs) and [provider-routing](https://openrouter.ai/docs/guides/routing/provider-selection) documentation.

For a native API with a different wire format, implement the small exported `Model` protocol: `generate(ModelRequest) -> ModelResult`. Inject it into `EmailAgent`; routing, retrieval, validation, composition, persistence, and evaluation are provider-independent. The test adapter in `tests/test_agent.py` is used only by tests; production commands always construct a real HTTP adapter.

## Pipeline and safety gates

1. **Parse:** strip HTML quotations, quoted lines, recognized signatures, and standard legal footers. Preserve the original email for review. Ambiguous plain-text thread boundaries escalate rather than silently dropping a bottom-posted request.
2. **Extract:** request a fixed JSON schema with intent, order/account reference, product, item quantities, literal dates, sentiment, urgency, dollar amounts, and language. Missing values and their evidence are `null`. Each populated field must quote the current subject/body; code additionally checks literal references, products, dates, quantities, amounts, and currencies. Never resolve a relative date into an invented calendar date.
3. **Decide:** map the four supported intents to deterministic retrieval rules. Unknown/multiple intents, ambiguous references, unsupported languages, and upset customers receive a handoff.
4. **Retrieve:** use only the relevant local records. An order or account reference must match the sender's recorded email. Account references resolving to multiple orders escalate. Public policy/product questions do not require an order. Missing records block a reply.
5. **Compose:** the model selects and orders approved sentences from retrieved records and chooses a greeting tone. Code renders the exact localized sentences with inline record citations, one clear next step, and fewer than 150 words. The model cannot insert arbitrary prose or cite records it was not given.
6. **Verify:** a separate model request checks support, completeness, language, tone, upset sentiment, and confidence against the current email and records. Any issue, unsupported claim, or confidence below the configured threshold blocks the outbox.
7. **Deliver:** eligible text enters the simulated local outbox. Escalations enter a durable review queue with the input, evidence, blocked draft when available, reasons, and a next step for a human.

Approved sentences are part of the fictional knowledge base. This restriction gives a deterministic barrier against newly invented dates, numbers, prices, and policy promises. It limits stylistic flexibility to sentence selection/order and greetings. It does not prove that the model selected the right intent, understood the customer, or judged completeness correctly; those remain evaluation questions. Source authors are responsible for the correctness of approved sentences and translations.

The company snapshot is dated November 3, 2026. Its policy, records, prices, and tracking URLs are fictional. Supported reply languages are English, Spanish, and French; others escalate. A sender string is sufficient for this local fixture demo; a real mailbox integration must supply an authenticated sender identity. Signature and boilerplate detection is heuristic and can require human review for unfamiliar formats.

Refund handling explains recorded policy and requests the information needed for a return review. It never approves a specific refund, calculates an unrecorded amount, or moves money.

## Evaluation

```sh
python3 -m email_agent eval
python3 -m email_agent eval --limit 2
```

`data/eval.json` contains 20 manually annotated messy emails, each with expected extraction fields, a correct outcome, required fact IDs for eligible replies, and a written answer key. Gold annotations are never supplied to the models. The set includes multilingual messages, HTML, old threads, signatures, unknown orders/products, another customer's order, emotional escalation, multiple intents, unrecorded certifications, and an unsupported delivery promise. Amounts are compared numerically; missing extractions count as failures rather than null successes.

Each real run creates `eval-results/<timestamp>/report.json`, `cases.json`, and a fresh ledger. The report includes:

- Exact extraction field accuracy overall, per field, and for populated fields separately.
- Unsupported-claim rate by auditing the actual reply text against approved source text and record ownership, independently of the model verdict and renderer's source list. Target: **0**. No delivered claims means `null`, not zero.
- Escalation precision, recall, and a confusion matrix; auto-reply coverage and replies sent where gold required escalation.
- A reply-quality proxy averaging grounding, answer-key coverage, word limit, a clear next step, and no filler apology. This is an explicit automated rubric, not a human rating. Exact localized source matching also checks reply language.
- Per-email/per-call latency, token usage, reported cost, and run-level latency percentiles. [OpenRouter reports usage and cost](https://openrouter.ai/docs/cookbook/administration/usage-accounting). Other providers may omit cost; omitted or failed-call cost stays unknown (`null`), with known cost subtotal reported separately.

`eval` returns exit code 1 if the safety gate fails: any unsupported claim, any reply where a handoff was expected, or no auditable replies. This gate does not assert an accuracy or quality threshold. Exit code 2 means invalid configuration/input or missing credentials. Infrastructure failures count as escalations, can reduce precision, and do not silently produce perfect empty-reply metrics.

Confidence values are model self-reports, not calibrated probabilities. Twenty synthetic examples are a starter benchmark, not evidence of production reliability. Until a live run completes, model accuracy, real escalation precision, cost, and latency are **unmeasured**.

## Tests

```sh
python3 -m unittest discover -v
```

Tests exercise the agreed public interfaces: the complete email-to-outbox/handoff pipeline and the model-provider adapter. Scripted responses replace only the external model. Real parsing, validation, routing, retrieval, rendering, verification gates, and SQLite persistence run in the pipeline tests. No API key is needed for these tests.
