# Customer email agent checkpoint

Saved: 2026-11-06. Workspace: `/Users/pranavj/Projects/email`.

## Implemented

- Fictional Northstar Goods customer support pipeline: parse, validated extraction, deterministic routing, record retrieval, grounded drafting, independent verification, and human handoff.
- Provider-neutral Chat Completions adapter with OpenRouter configuration, fast/frontier extraction routing, and per-email cost and latency records.
- Gmail OAuth connection, threaded drafts, and explicit automatic-send mode with durable duplicate protection. Uncertain sends require human review and are never automatically retried.
- Active Gmail polling defaults to **5 seconds**. The local dashboard refreshes every **2 seconds**, with evidence, confidence, delivery decisions, human-review queue, and pause/resume controls.
- Demo subjects accept the whole word `northstar` or `nordstar`, case insensitive, including `[Northstar Demo]`, replies, and forwards. Custom tags retain prefix matching after reply/forward prefixes. Fictional any-sender mode supports a third demo email address.
- Refund amounts above **USD 20**, ambiguous or missing refund amounts, upset customers, missing facts, unsupported claims, and insufficient confidence require human review. No payments or refunds are executed.
- Timestamped terminal and JSONL telemetry for polls, model usage, cost, latency, confidence, send/review decisions, and safe error codes.
- Twenty annotated evaluation examples and a recording guide in `GMAIL_DEMO.md`.

## Validation at this checkpoint

- `.venv/bin/python -m unittest discover -q`: **76 tests passed** on 2026-11-06.
- `node --check email_agent/static/dashboard.js`: passed.
- Tests use scripted external Gmail/model adapters. They do not establish real-model benchmark accuracy or successful live delivery.
- Real-model evaluation and the final Gmail recording still need to be run locally. The user's running server must be restarted after code changes; saving this checkpoint does not start or restart it.

## Resume the demo

From this checkout, after stopping any existing server with Ctrl+C:

```sh
.venv/bin/python -m email_agent dashboard --send --interval 5
```

Open `http://127.0.0.1:8765`. In another terminal:

```sh
tail -n 30 -f runtime/gmail/agent.jsonl
```

Send a fresh test email from a third address to the connected Gmail mailbox. Success example:

```text
Subject: [Northstar Demo] Order status

Where is order NS-1001?
```

Human-review example:

```text
Subject: [Northstar Demo] Refund request

Please refund $25.00 for my Desk Lamp. My order reference is NS-1002.
```

Keep the existing `.env` and `runtime/` locally: they hold the API configuration, Gmail authorization, delivery ledger, logs, and scan state. Do not delete the ledger to rerun examples; send new messages instead.

## Saved source and remaining Git work

A timestamped source archive is stored under ignored `checkpoints/`. It includes source, tests, fictional fixtures, project instructions, specs, and documentation. It excludes `.git`, `.env`, credentials, tokens, `runtime/`, virtual environments, generated caches, and evaluation output. It is a source checkpoint; it does not back up mailbox state or credentials.

There are currently **no Git commits and no configured remote**. The corrected requested remote is `https://github.com/prnvjn/email-agent.git`, and the requested destination directory is `/Users/pranavj/Projects/email-agent`; neither change has been completed. This workspace exposes `.git` as read-only, so saving this checkpoint does not create a commit or push. All project files remain saved locally.
