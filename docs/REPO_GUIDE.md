# Email agent: repo guide

A map of `prnvjn/email-agent` as it is on `main` (commit `6361947`, "Build customer email agent", Nov 6, 2026). Written Dec 18, 2026 after reading the code and running the test suite. No model calls were made, so this guide reports no eval results.

## What it is today

A customer-support email agent for **Northstar Goods**, a fictional store. It reads customer emails, works out what the customer wants, looks up that customer's records in a local JSON catalog, writes a reply built only from pre-approved sentences, has a second model check the reply, and then either saves the reply (local outbox or Gmail draft), sends it (only in explicit send mode), or hands it to a human review queue.

It runs as a local command-line tool plus a local dashboard on `127.0.0.1:8765`. It is single-user and single-company: one Gmail token file, one catalog file, one SQLite file.

## Folder map

| Path | What it holds |
| --- | --- |
| `email_agent/__main__.py` | CLI entry point: `run`, `eval`, `review`, `outbox`, `check`, `gmail ...`, `dashboard`. |
| `email_agent/engine.py` | The pipeline (`EmailAgent.process`): routing, retrieval, rendering, verification gates, handoff. |
| `email_agent/parsing.py` | Stage 1: strips HTML quotes, quoted lines, signatures and legal footers; flags ambiguous threads. |
| `email_agent/extraction.py` | Stage 2 checks: every extracted value must be backed by an exact quote from the email. |
| `email_agent/schemas.py` | JSON schemas for extraction, draft selection and verification, plus a small schema validator. |
| `email_agent/rules.py` | Deterministic refund-amount recognition (fails closed on unknown wording). |
| `email_agent/prompts.py` | System prompts for extract, draft and verify. All say email content is untrusted data. |
| `email_agent/providers.py` | Chat Completions HTTP adapter (OpenRouter by default), strict JSON parsing. |
| `email_agent/types.py` | `InboundEmail`, `Settings` (models, thresholds, refund limit), model protocol. |
| `email_agent/storage.py` | `Ledger`: SQLite tables `emails` (pipeline results) and `mailbox_messages` (Gmail delivery state). |
| `email_agent/gmail.py` | Gmail ingestion: MIME parsing, demo subject/sender filters, threaded draft/send payloads, duplicate claims. |
| `email_agent/gmail_auth.py` | Local Google OAuth (Desktop client, loopback), token file, direct Gmail REST client `GmailHTTP`. |
| `email_agent/gmail_cli.py` | `gmail init/auth/once/review/deliveries/watch`. |
| `email_agent/subjects.py` | Demo subject matching (`northstar`/`nordstar` words or a custom prefix). |
| `email_agent/monitor.py` | Background polling thread (every 5 s), state file, JSONL telemetry, pause/resume, worker lock. |
| `email_agent/dashboard.py` + `static/` | Loopback-only dashboard server and its HTML/JS/CSS. |
| `email_agent/evaluation.py` | The 20-case eval scoring and safety gate. |
| `config.json` | Provider, model roles, thresholds, refund limit. |
| `data/company.json` | Fictional catalog: orders, products, approved sentences ("facts") in en/es/fr. |
| `data/eval.json` | 20 annotated eval emails with expected fields and outcomes. |
| `examples/` | Two sample emails for `run`. |
| `tests/` | 76 unittest tests with scripted model and Gmail adapters; no API key needed. |
| `README.md`, `GMAIL_DEMO.md`, `PROJECT_CHECKPOINT.md`, `GLOSSARY.md` | Usage, Gmail demo recording guide, Nov 6 checkpoint, domain glossary. |
| `.scratch/`, `docs/agents/`, `AGENTS.md` | Local markdown specs and agent instructions (issues tracked as files under `.scratch/`). |
| `runtime/` (ignored) | SQLite DB, Gmail token and client files, monitor state, telemetry. |

## Data flow through the 7 stages

```
email (sender, subject, body)  or  Gmail message (raw MIME)
  1 Parse      parsing.clean_body: drop quotes/signatures/footers; ambiguous thread -> handoff
  2 Extract    fast model -> JSON schema; code checks quotes; retry with frontier model if invalid/low confidence
               confidence < 0.90 -> handoff
  3 Decide     engine.process: upset -> handoff; ambiguous request/reference -> handoff;
               refund: one explicit USD amount required; > $20 -> handoff
  4 Retrieve   engine._retrieve: match order/account, check order belongs to sender,
               collect approved facts for the intent and language from the catalog
  5 Compose    fast model picks fact IDs + tone; code renders exact approved sentences with citations,
               one next step, < 150 words
  6 Verify     separate verify model checks support, completeness, language, tone, upset, business rules;
               confidence < 0.95 or any issue -> handoff
  7 Deliver    status "ready" -> local outbox / Gmail draft / Gmail send (send mode only)
               otherwise -> durable review queue with reasons and evidence
```

Gmail path (`gmail.py`, `GmailDemo.process`): claim the message in `mailbox_messages` (duplicate protection) -> fetch raw message -> check it is in INBOX, after activation, matches the demo subject and sender, is not automated, has no attachments -> run the pipeline with `source_id = gmail:<mailbox>:<message_id>` -> if ready, build a threaded reply -> persist `send_pending`/`draft_pending` **before** the remote write -> send or create draft -> record `sent`/`draft_created`, or `send_uncertain`/`draft_uncertain` if the result is unknown (never retried automatically).

## How to run

```sh
python3 -m venv .venv && . .venv/bin/activate
python3 -m unittest discover -v          # 76 tests, no key needed
cp .env.example .env                    # add OPENROUTER_API_KEY for real model calls
python3 -m email_agent check            # shows config; exit 2 if no key
python3 -m email_agent run examples/status.json
python3 -m email_agent eval             # 20 real-model cases; needs the key
python3 -m email_agent review           # human handoffs
python3 -m email_agent outbox           # simulated deliveries
```

Gmail demo (optional Google libraries, see `GMAIL_DEMO.md`):

```sh
.venv/bin/python -m pip install 'google-auth-oauthlib>=1.2' 'google-auth[requests]>=2.0'
.venv/bin/python -m email_agent gmail auth
.venv/bin/python -m email_agent gmail init --any-sender --subject-prefix nordstar --force
.venv/bin/python -m email_agent dashboard          # drafts only
.venv/bin/python -m email_agent dashboard --send   # auto-send replies that pass all gates
```

**Checked on Dec 18, 2026:** `python3 -m unittest discover -q` ran 76 tests, all OK (Python 3.13.5). `eval` was not run because no API key is configured on the review machine; it printed "Live evaluation requires OPENROUTER_API_KEY ... No model evaluation was run." Model accuracy, cost and latency are therefore not reported here.

## Where config lives

| Setting | Location |
| --- | --- |
| Model provider URL, key variable name, output mode, timeout | `config.json` -> `provider` |
| Model per role (fast, frontier, verify) | `config.json` -> `models` |
| Extraction 0.90 / verification 0.95 thresholds | `config.json` -> `thresholds` |
| Refund handoff limit ($20) | `config.json` -> `rules.refund_handoff_above_usd` |
| API key | environment or ignored `.env` beside `config.json` |
| Company data and approved sentences | `data/company.json` (copied to `runtime/gmail/company.json` by `gmail init`) |
| Gmail demo sender / any-sender / subject prefix | `runtime/gmail/demo.json` |
| Gmail OAuth client and token | `runtime/gmail/credentials.json`, `runtime/gmail/token.json` |
| Send vs draft | CLI flag `--send` on `dashboard` / `gmail watch` |
| Poll interval (5-300 s) | `--interval` |

## Glossary

- **Inbound email**: one customer message (sender, subject, body).
- **Customer ask**: the current request, without signatures or quoted history.
- **Extraction**: the structured JSON of intent, reference, product, amounts, sentiment, language, with evidence quotes.
- **Source record / fact**: an approved sentence from an order, product or policy record, with translations.
- **Approved sentences**: the only text a reply can contain (plus a greeting). The model picks and orders them.
- **Verification**: the independent model check of the rendered reply.
- **Gate**: a rule that must pass before a reply is delivered; failing any gate means human review.
- **Handoff / review queue**: a stored case for a human, with reasons and evidence.
- **Ledger**: the SQLite store of pipeline results and Gmail delivery states.
- **Delivery mode**: `draft` (create a Gmail draft) or `send` (send automatically).
- **Uncertain send/draft**: the remote write's outcome is unknown; a human must check Gmail before any retry.
- **Any-sender mode**: demo mode that remaps fictional sample orders to whoever sent the email.
- **Telemetry**: JSONL events in `runtime/gmail/agent.jsonl` (polls, model calls, decisions, errors).
