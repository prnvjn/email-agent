# Email agent: production plan

Goal: turn the Northstar Goods demo into a multi-tenant product. Each company signs in with Google, connects its own support inbox, loads its own policies and order data, and gets drafts or (only if it opts in) auto-sent replies for safe cases that pass every gate.

Decisions already made by Pranav (Dec 18, 2026):
- Product for any company that needs a support rep; the Northstar demo and seed data stay as a sample tenant.
- Split of work: the assistant does setup and docs; Pranav builds features with Codex.
- Gmail access goes through a **Gmail MCP server**, behind a mail-provider interface so the pipeline doesn't care.
- Users sign in with **Google**.
- **Free tiers only**.
- **Auto-send only for safe cases that pass all gates**; everything else becomes a draft or goes to review. Configurable per tenant, **drafts-only by default**.

Research date for hosting and Google requirements: Dec 18, 2026. Links are listed at the end.

## Decisions (Dec 18, 2026)

Tracked in issue #1. These are Pranav's final choices for the first hosted release:

1. **Hosting:** Render free web service plus Neon free Postgres, not Cloud Run. Render sleeps after 15 minutes idle and takes about a minute to wake. Render cron jobs are not free, so the scheduler tick (#19) comes from a scheduled GitHub Actions workflow, or a free external cron, calling an authenticated `/internal/tick` endpoint; that call also wakes the service.
2. **Gmail MCP:** Google's official remote Gmail MCP server (`https://gmailmcp.googleapis.com/mcp/v1`). The spike (#9) is scoped to that server.
3. **Sign-in:** one Google sign-in does both: it logs the user in and connects the support inbox in a single OAuth consent with combined scopes (#12 and #13).
4. **Failed gates with auto-send on:** the case goes to both the review queue in the dashboard and a Gmail draft (#16).
5. **Model calls:** one shared OpenRouter key owned by Pranav, with a budget per tenant (#18).
6. **Setup work:** the assistant does the 3 setup issues (CI #2, Docker/Render deploy #3, Postgres migrations #4).

## 1. Review findings

What is solid:
- Clear 7-stage pipeline with deterministic checks around every model call (schema validation, evidence quotes, approved-sentence rendering, separate verifier).
- Fail-closed behavior: errors, invalid output and uncertainty all end in human review.
- Good duplicate protection: messages are claimed in SQLite before work, and a pending state is written before any remote draft/send, so uncertain sends are never retried automatically.
- Pause/resume is coordinated with in-flight sends; a file lock stops two workers running at once.
- Telemetry avoids email bodies, prompts, keys and tokens.
- 76 unit tests pass (run Dec 18, 2026, no key needed).

What blocks production or multi-tenancy:

| # | Finding | Where |
| --- | --- | --- |
| 1 | Single tenant everywhere: one catalog file, one Gmail token file, one SQLite DB, one demo config. No tenant, user or membership concept. | `gmail_cli.py`, `monitor.py`, `storage.py` |
| 2 | Storage is a local SQLite file. Free hosts have ephemeral disks (Render deletes local files on restart or spin-down), so it must move to a hosted Postgres. | `storage.py`, monitor state JSON |
| 3 | Local-only runtime pieces: `fcntl` worker lock, background thread, `ThreadingHTTPServer`, JSON state files, `chmod` on files. Fine on a normal Python host, not on serverless/WASM runtimes. | `monitor.py`, `dashboard.py` |
| 4 | Dashboard is loopback-only with a per-process control token. There is no user login, and it exposes message data to anyone who can reach it if bound publicly. | `dashboard.py` |
| 5 | Gmail is called directly over REST (`GmailHTTP`), with a Desktop OAuth client and a local browser flow. Needs a web OAuth flow and an MCP client. | `gmail_auth.py` |
| 6 | Ingestion is tied to the demo: subject must contain `northstar`/`nordstar` or a prefix; optional sender allowlist; any-sender mode remaps fictional orders. | `gmail.py`, `subjects.py`, `gmail_cli.py` |
| 7 | Company-specific rules in code: order references matched with `\bNS-\d+\b`; greetings only for en/es/fr; refund rule in USD only. | `engine.py`, `rules.py` |
| 8 | Catalog is a hand-edited JSON file. A tenant needs to upload or sync policies, approved sentences and orders. | `data/company.json` |
| 9 | Send vs draft is a process flag (`--send`), not a per-tenant setting. | `__main__.py`, `monitor.py` |
| 10 | Sender identity: `From` is trusted as-is and matched to order owner. Spoofed `From` could pull another customer's order details into a reply. Needs SPF/DKIM/DMARC results (Authentication-Results) before auto-send. | `engine.py` `_retrieve`, `gmail.py` |
| 11 | Prompt injection: prompts mark email as untrusted and replies are limited to approved sentences, which limits damage. But a crafted email can still steer intent/extraction, and nothing tests injection explicitly. | `prompts.py` |
| 12 | No rate limits, per-tenant budgets or cost caps; one noisy sender can drive model spend. | all |
| 13 | No data retention or deletion; full email bodies and pipeline records are kept forever in SQLite. | `storage.py` |
| 14 | Secrets (OAuth refresh tokens) are plain JSON files on disk. | `gmail_auth.py` |
| 15 | No CI, no dependency lock, no Dockerfile, no deployment config. Python 3.9+ declared. | repo root |
| 16 | Review queue can be marked handled but a human cannot edit and send a draft from the dashboard. | `dashboard.py`, `monitor.py` |
| 17 | Real-model eval has not been run in this review (no key on the review machine). No accuracy numbers are claimed. | `evaluation.py` |

## 2. Target architecture

```mermaid
flowchart LR
  U[Company user] -->|One Google sign-in\ncombined scopes| GO[Google OAuth web flow\nlogin + inbox refresh token]
  GO --> WEB[Web app + API\nPython on Render free]
  GO --> SEC[(Encrypted token store\nin Postgres)]
  CRON[Scheduler\nGitHub Actions cron] -->|POST /internal/tick| WORK[Worker tick]
  PUSH[Gmail push via Pub/Sub\noptional later] -.-> WORK
  WORK --> MP[MailProvider interface]
  MP --> MCP[Gmail MCP provider\ngmailmcp.googleapis.com]
  MP --> API[Gmail API provider\nexisting, kept for fallback/tests]
  MP --> FAKE[In-memory provider\ntests and demo]
  WORK --> PIPE[7-stage pipeline\nper tenant catalog + rules]
  PIPE --> LLM[OpenRouter models]
  PIPE --> POL{Tenant delivery policy}
  POL -->|drafts_only default| DRAFT[Create draft in tenant inbox]
  POL -->|auto_send_safe and all gates pass| SEND[Send threaded reply]
  POL -->|gates fail| BOTH[Review queue + Gmail draft]
  WEB --> DB[(Postgres: Neon free\ntenants, users, catalogs, ledger, jobs)]
  WORK --> DB
```

### Mail-provider interface

The pipeline should only see a small interface. Proposed shape (to be confirmed in the design issue):

```python
class MailProvider(Protocol):
    def account(self) -> MailboxProfile: ...              # connected address
    def list_new(self, query: str, since_ms: int) -> list[MessageRef]: ...
    def get_message(self, message_id: str) -> InboundMessage: ...  # normalized headers + body
    def create_draft_reply(self, reply: OutboundReply) -> Receipt: ...
    def send_reply(self, reply: OutboundReply) -> Receipt: ...
    def find_reply(self, marker: str, thread_id: str) -> Receipt | None: ...  # reconcile uncertain sends
```

Implementations: `GmailApiProvider` (today's `GmailHTTP`, kept for fallback and tests), `GmailMcpProvider` (Streamable HTTP MCP client to Google's remote Gmail MCP server, using that tenant's OAuth access token), and `MemoryProvider` for tests and the demo.

### Gmail MCP: what Google's docs say (checked Dec 18, 2026)

- Google's own remote Gmail MCP server (`https://gmailmcp.googleapis.com/mcp/v1`) became generally available on Nov 24, 2026. Google's setup guide describes a multi-user setup ("If multiple users will sign in with your OAuth client").
- Each call carries the user's OAuth bearer token, so per-tenant access is possible by using each tenant's token. Our backend acts as the MCP client.
- The OAuth client must have **"Use this client for an AI-powered agent"** selected, or calls can be rejected with an invalid-token error.
- Request offline access (`access_type=offline`) to get a refresh token; otherwise Google mentions hourly sign-in prompts for web clients.
- Scopes listed for the MCP server: `gmail.readonly`, `gmail.compose`, `gmail.modify` (plus `gmail.settings.basic` only for filters). The same restricted-scope verification applies as for the Gmail API.
- Tools: `search_threads` (returns threads with up to 5 messages each, no bodies), `get_message` / `get_thread` (formats PLAIN_TEXT, FULL_CONTENT, MINIMAL, METADATA_ONLY, RAW), `create_draft` (supports `replyToMessageId` for threaded replies), `send_message` (supports `draftId`, `replyThreadId`, `replyToMessageId`), `reply`.
- Since Dec 1, 2026, `RAW` format fails for messages with attachments or complex multiparts. The structured formats (`PLAIN_TEXT`/`FULL_CONTENT`) return sender, recipients, subject, labels, `internalDate`, `threadId` and attachment metadata, but the documented output fields do **not** include `Reply-To`, `Auto-Submitted`, `List-Id`, `Precedence` or `Authentication-Results`. Today's code uses those headers to skip automated mail, detect Reply-To mismatches and (proposed) check sender authentication. Options: use `RAW` for simple messages and route others to review, use Gmail search operators such as `-category:promotions`, or keep the Gmail API provider for reads. Needs a spike.
- `/mcp/v1` can ask for human approval through MCP form elicitation before sensitive actions such as sending. `/mcp/v1self` exists for hosts without elicitation and does not list `send_message` or `reply`, but does list `create_draft`. Whether an unattended backend can send through MCP without an interactive approval is **unverified**; test it in the MCP spike. Drafts-only default lowers the risk.
- The popular community server `GongRzhe/Gmail-MCP-Server` was archived by its owner on Mar 3, 2026, and is a local stdio server with one local token, so it is not a good fit for multi-tenant hosting.

## 3. Hosting comparison (free tiers, checked Dec 18, 2026)

| Option | Runs this Python code as-is? | Sleep / cold start | Free limits | Database | Scheduler / cron | Notes |
| --- | --- | --- | --- | --- | --- | --- |
| **Cloudflare Workers (Python)** | Mostly, but not as-is: `fcntl` is excluded; `threading` imports but is not functional; filesystem is in-memory and ephemeral; local SQLite file cannot persist. Needs a port to Workers handlers, D1 or Hyperdrive. | No sleeping; deploy-time memory snapshot reduces cold starts. | Free: 100,000 requests/day, **10 ms CPU per request and per cron**, 128 MB memory, 50 subrequests. Waiting on network (LLM calls) does not count as CPU. | D1: 500 MB per DB, 5 GB per account on Free. Hyperdrive can reach Neon Postgres. | Cron Triggers: 5 per account. Queues on Free: 10,000 operations/day, 24 h retention. | Containers need the $5/month Workers Paid plan. Reaching Google's remote MCP server over HTTPS is fine. |
| **Google Cloud Run + Neon** | Yes, a container runs normal CPython, threads, locks. | Scales to zero when idle; cold start on next request. | Request-based billing free tier: 2 million requests, 180,000 vCPU-seconds, 360,000 GiB-seconds per month. | Neon free (below). | Cloud Scheduler: 3 jobs per billing account free. Pub/Sub free tier 10 GiB/month for Gmail push later. | Needs a Google Cloud billing account enabled (confirm before setup). Same Google project can hold the OAuth client and Pub/Sub. |
| **Render free web service + Neon** | Yes. | Spins down after 15 min without inbound traffic; spin-up about 1 minute. Local files lost on spin-down/restart. | 750 free instance hours per workspace per month; may suspend free services with unusually high outbound traffic. | Render free Postgres expires after 30 days (1 GB), so use Neon instead. | Render cron jobs are not in the free service list; use an external scheduler. | Simplest deploys from GitHub. |
| **Koyeb free instance + Neon** | Yes. | Free instance scales to zero after 1 hour idle; cannot disable. | One free web service, 512 MB RAM, 0.1 vCPU. | Koyeb free Postgres is limited to 5 hours active time, so use Neon. | External scheduler. | Small CPU share. |
| Vercel Hobby (for reference) | Python functions possible, but no long-running worker. | Serverless. | Hobby limits. | Neon via integration. | Hobby cron runs **once per day** only. | Not suitable for polling a support inbox. |

Database options: **Neon free**: 100 CU-hours per project per month, 1 GB storage per project (20 GB per account), scale to zero after 5 min inactivity (cannot disable on Free), pooled connections via `-pooler` host. **Supabase free**: 500 MB database, pauses after 1 week of inactivity. Neon fits better for a scale-to-zero app.

External scheduler fallback: scheduled GitHub Actions workflows are free on public repositories, but can start late; fine as a backup trigger.

### Cloudflare Workers verdict

Workers is attractive: no sleeping, built-in cron, queues and D1, and it can call Google's remote Gmail MCP server over HTTPS. For this exact app on the **free** plan it is a poor fit:

1. **10 ms CPU per invocation** on Workers Free. The pipeline parses MIME and HTML, runs many regexes, validates JSON schemas and hashes content, and Python on Workers runs through Pyodide (WebAssembly), which adds overhead. Whether one email fits in 10 ms is unmeasured, but the margin is thin, and one overrun fails the request. Workers Paid raises CPU limits but costs $5/month, which breaks "free tiers only".
2. **Porting work**: the worker lock (`fcntl`), threads, local files, SQLite and the standard-library HTTP server would all need replacing; Google's OAuth libraries would be replaced by plain HTTP calls.
3. **Runtime model**: a polling loop in a thread becomes cron + queue consumers, and the dashboard becomes request handlers. Doable, but it is a rewrite of the runtime, not a deploy.

Chosen stack (Dec 18, 2026): **Render free web service running the existing Python app in Docker, plus Neon free Postgres, plus a scheduled GitHub Actions workflow (or free external cron) calling a protected `/internal/tick` endpoint.** Render avoids Cloud Run's billing-account requirement; the trade-off is that the free service sleeps after 15 minutes idle and takes about a minute to wake, and Render cron jobs are not free, so the external tick wakes it. A hybrid stays possible later (for example a Cloudflare Worker receiving Gmail push notifications).

## 4. Hosting setup steps (Render free + Neon free)

Prerequisites: GitHub repo, Neon account, Render account, Google Cloud project for OAuth and Gmail MCP.

1. **Neon database**
   1. In Neon, create a project `email-agent` in a region close to your Render service (for example US East).
   2. Create a database `email_agent` and a role for the app.
   3. Copy the **pooled** connection string (host ends in `-pooler`) for the app, and keep the direct string for migrations.
   4. Store both only as secrets, never in Git.
2. **Make the app deployable** (setup issues #2, #3, #4): add CI, pinned deps, a `Dockerfile`, `render.yaml`, `GET /healthz`, `POST /internal/tick` (secret-checked), and Postgres migrations.
3. **Google Cloud project (OAuth and Gmail MCP)**
   1. Create or pick a project; enable Gmail API and Gmail MCP API.
   2. Google Auth Platform: configure Branding, set Audience to External. Keep publishing status **Testing** and add test users while developing (Testing authorizations expire after 7 days, so reconnect weekly).
   3. Create a **Web application** OAuth client for the combined sign-in and inbox-connection consent, with your Render URL callback path; select "Use this client for an AI-powered agent" so the client can call Google's remote Gmail MCP server.
4. **Render free web service**
   1. Connect `prnvjn/email-agent` in Render using `render.yaml` (Dockerfile runtime, free plan, health check `/healthz`).
   2. Set environment variables in Render (never in Git): `DATABASE_URL`, `OPENROUTER_API_KEY` (one shared key owned by Pranav), `TICK_SECRET`, and later the Google OAuth client ID/secret and token-encryption key.
   3. Confirm `GET /healthz` responds. Note: Render's free web service sleeps after 15 minutes idle and takes about a minute to wake on the next request.
   4. Add the Render URL to the Google OAuth client's authorized redirect URIs and origins.
5. **Scheduler (issue #19)**: Render cron jobs are not free, so add a scheduled GitHub Actions workflow (or a free external cron) that sends `POST /internal/tick` with the tick secret header and a timeout long enough for the ~1 minute cold start. That request also wakes the service.
6. **Verify**: sign in with Google (connecting the inbox in the same consent, drafts-only by default), send a test email, confirm a draft appears and the case shows in the review queue. Only then consider enabling `auto_send_safe` for that tenant.
7. **Later**: Gmail push via Pub/Sub (watch must be renewed at least every 7 days) to cut polling; custom domain; OAuth verification submission.

## 5. Production blockers

1. **Google OAuth verification and security assessment.** `gmail.readonly`, `gmail.compose` and `gmail.modify` are **restricted** scopes; `gmail.send` is sensitive. Apps that use restricted scopes and store or transmit that data on servers need restricted-scope verification **and** an annual security assessment by a Google-approved assessor (CASA); Google says the process can take several weeks. Until verified: in Testing, only up to 100 listed test users can authorize, and their authorizations expire after 7 days; in production unverified, users see the unverified-app screen and a lifetime cap of 100 new users applies. Fine for demos and pilots with test users; a blocker for self-serve onboarding of other companies.
2. **Gmail MCP fit for unattended, per-tenant use.** Per-user tokens work in principle, but RAW format limits, missing header fields, and possible elicitation approval on sends must be tested (see section 2).
3. **Secret storage.** Per-tenant refresh tokens must be encrypted at rest with a key held outside the database; today's plain token files are not acceptable on a server.
4. **PII and retention.** Customer emails contain personal data. Restricted-scope rules expect apps to be able to delete user data on request. Needs retention periods, tenant deletion, export, and a privacy policy (also required for OAuth verification).
5. **Sender authenticity and prompt injection.** Auto-send must require authenticated sender signals, and injection attempts must go to review. Add injection cases to the eval set.
6. **Idempotency.** Keep claim-before-work and pending-before-write, but move them to Postgres with unique constraints; add reconciliation for uncertain sends (look for the reply marker in the thread) instead of manual-only recovery.
7. **Rate limits and quotas.** Gmail API and MCP quotas, OpenRouter rate limits; add backoff and per-tenant limits.
8. **Cost controls.** Per-tenant daily model budget, per-sender throttle, global kill switch; record cost per tenant.
9. **Free-tier limits.** Scale-to-zero hosts stop background threads, so polling must be driven by a scheduler; Neon free compute suspends after 5 minutes idle (first query after that is slower) and has 100 CU-hours per month.
10. **Eval evidence.** No real-model eval results are recorded here; run `python3 -m email_agent eval` with a key before trusting thresholds, and report only what it prints.

## 6. Phased plan

| Phase | Outcome | Who |
| --- | --- | --- |
| 0. Baseline and setup | CI runs tests (#2); pinned deps, Dockerfile and `render.yaml` (#3); Postgres migrations (#4); docs in repo. | Setup (assistant) |
| 1. Storage and tenancy | Postgres ledger; tenants, users, memberships; tenant-scoped queries. | Features (Pranav + Codex) |
| 2. Mail provider + MCP | `MailProvider` interface; Gmail API provider behind it; Gmail MCP provider; MCP spike results. | Features |
| 3. Sign-in and onboarding | Combined Google sign-in + inbox consent (#12); encrypted token storage (#13); tenant catalog upload (#14); configurable order reference and languages (#15). | Features |
| 4. Delivery policy and safety | Per-tenant drafts-only default / auto_send_safe with failed gates creating both a review item and a draft (#16); sender authentication + injection tests (#17); per-tenant budgets on the shared OpenRouter key (#18). | Features |
| 5. Hosted operation | Scheduler tick endpoint; DB job lock; hosted review dashboard with login; retention and deletion. | Setup + features |
| 6. Launch readiness | Real eval runs per tenant sample data; OAuth verification prep; monitoring and alerts. | Pranav |

## 7. Suggested improvements beyond the issues

- Let reviewers edit a blocked draft and send it from the dashboard, with an audit trail.
- Per-tenant eval sets generated from that company's real (anonymized) emails.
- Track human edits to drafts as feedback to improve approved sentences.
- Support more mail providers later (Microsoft 365) through the same `MailProvider` interface.
- Add a status page per tenant: last poll, last error, token health, budget used.

## 8. Sources (checked Dec 18, 2026)

- Google restricted scope verification: https://developers.google.com/identity/protocols/oauth2/production-readiness/restricted-scope-verification
- Gmail API scopes: https://developers.google.com/workspace/gmail/api/auth/scopes
- Google Auth Platform audience and publishing status: https://support.google.com/cloud/answer/15549945
- Gmail MCP server reference: https://developers.google.com/workspace/gmail/api/reference/mcp
- Configure the Gmail MCP server: https://developers.google.com/workspace/gmail/api/guides/configure-mcp-server
- Gmail API release notes (MCP GA Nov 24, 2026; RAW change Dec 1, 2026): https://developers.google.com/workspace/gmail/release-notes
- Gmail push notifications: https://developers.google.com/workspace/gmail/api/guides/push
- Cloudflare Workers limits: https://developers.cloudflare.com/workers/platform/limits/
- Python Workers: https://developers.cloudflare.com/workers/languages/python/ and stdlib https://developers.cloudflare.com/workers/languages/python/stdlib/
- Cloudflare Queues pricing: https://developers.cloudflare.com/queues/platform/pricing/
- Cloudflare D1 limits: https://developers.cloudflare.com/d1/platform/limits/
- Cloudflare Hyperdrive limits: https://developers.cloudflare.com/hyperdrive/platform/limits/
- Cloudflare Containers pricing: https://developers.cloudflare.com/containers/pricing/
- Cloud Run pricing: https://cloud.google.com/run/pricing
- Google Cloud free tier: https://docs.cloud.google.com/free/docs/free-cloud-features
- Cloud Scheduler pricing: https://cloud.google.com/scheduler/pricing
- Render free: https://render.com/docs/free
- Koyeb pricing FAQ: https://www.koyeb.com/docs/faqs/pricing and scale-to-zero: https://www.koyeb.com/docs/run-and-scale/scale-to-zero
- Vercel cron usage: https://vercel.com/docs/cron-jobs/usage-and-pricing
- Neon plans: https://neon.com/docs/introduction/plans and pooling: https://neon.com/docs/connect/connection-pooling
- Supabase pricing: https://supabase.com/pricing and pausing: https://supabase.com/docs/guides/platform/free-project-pausing
- GitHub Actions billing: https://docs.github.com/en/billing/concepts/product-billing/github-actions
- Archived community Gmail MCP server: https://github.com/GongRzhe/Gmail-MCP-Server
