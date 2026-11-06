# Active Gmail agent and monitor

Status: active monitoring implemented; flexible subject filtering and terminal telemetry added

## User requirements

- Continuously monitor the connected Gmail mailbox instead of requiring a manual command for every email.
- Accept any sender in the fictional demo when the subject contains the whole word `nordstar` or `northstar` (case insensitive), including `[Northstar Demo]` and reply/forward prefixes. Custom subject tags remain scoped prefixes after reply/forward markers.
- Automatically reply only after the per-email extraction/evidence/verification thresholds pass. Existing defaults are extraction 0.90 and verification 0.95.
- Add a deterministic rule: a refund amount above USD 20 requires human intervention. Missing, ambiguous, or non-USD refund amounts require review rather than a guess.
- Show a simple local dashboard with agent state, messages, sent replies, human review reasons, extracted fields, confidence, cost, and latency. Provide pause/resume.
- Keep existing upset-customer, missing-facts, unsupported-claim, message ownership, and ambiguous-request gates.
- Continue using fictional demo company records. Replies may explain recorded policies; no money moves and no refund is approved or executed by this agent.

## Delivery and operation

- Explicit automatic-send mode uses the connected Gmail account and replies in the original conversation, to the original sender only.
- Persist send-pending state before the external write. Never automatically retry an uncertain send. Persist receipts and leave uncertain/interrupted work for a human.
- New active monitoring starts from activation time; do not automatically send replies to a pre-existing inbox backlog. Keep the start cursor across restarts.
- Keep the existing one-shot draft workflow available.
- Store data and readable logs under ignored `runtime/`; local dashboard listens only on loopback. Never expose credentials through dashboard or logs.
- Print and persist terminal telemetry for every polling cycle, including idle cycles, completed model usage/cost/latency, confidence and delivery decisions, and safe error codes. Do not log email bodies, prompts, or credentials. Unknown costs remain null.
- Overlap polling searches by five minutes for recently delayed Gmail indexing. When subject rules upgrade, rescan unprocessed mail since original activation, retaining duplicate protection and the activation boundary.
- Pause acknowledgment and remote send admission share a synchronization gate. Do not advance the scan cursor past paused work or a partially drained batch.
- A refund amount must be explicitly named as such; prices and fees cannot supply it. Unrecognized phrasing is reviewed. The independent verifier also receives the business rule.

## Validation

Exercise the complete email-to-send/handoff workflow and provider transport with scripted external responses. Cover USD20 boundary, above-limit/missing/ambiguous amounts, passing and failing verification, duplicate and uncertain sends, self-reply prevention, polling past already processed messages, pause immediately before sending, and dashboard state/control access.

Both review axes confirmed their findings fixed. The full suite passes, and the dashboard JavaScript passes syntax checking. The attempted live server start failed with `Operation not permitted` before worker initialization; no automatic messages were sent by that attempt. An escalated start request is pending. The user can start the reviewed app from an ordinary local terminal with `.venv/bin/python -m email_agent dashboard --send` and open `http://127.0.0.1:8765`.
