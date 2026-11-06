# Record a Gmail demo

Use your Gmail account to receive a clearly tagged test email and show either a verified reply draft or an automatic reply in the original conversation. All order/product/policy records remain fictional. A second test demonstrates human escalation. The original one-shot flow below creates drafts; the active mode explicitly enables automatic replies.

## Active monitoring with automatic replies

After the Google setup below, run:

```sh
.venv/bin/python -m email_agent gmail init --any-sender --subject-prefix nordstar --force
.venv/bin/python -m email_agent dashboard --send
```

Open **http://127.0.0.1:8765** and send a new email from a third address to your connected Gmail account. Its subject must contain the whole word `nordstar` or `northstar` (case insensitive). Examples: `[Northstar Demo] Order NS-1001`, `Re: [Northstar Demo] Order NS-1001`, and `Order NS-1001 - Northstar`. Custom configured tags still match at the start after ordinary `Re:`, `Fw:` or `Fwd:` prefixes. No manual per-email command is required: the worker polls every 5 seconds. Record the Gmail conversation beside the dashboard.

- **Success:** Subject `nordstar order status`; body `Where is order NS-1001?`. A reply is sent only after extraction and independent verification pass.
- **Small refund:** Subject `nordstar refund process`; body `Please explain the process for a $10.00 refund.`. The amount is within the limit; the agent may explain the recorded policy after verification. It does not promise or issue money.
- **Human intervention:** Subject `nordstar refund`; body `Please refund $25.00 for my Desk Lamp.`. The deterministic USD20 limit blocks sending and the case appears in the dashboard's review queue.

Extraction must score at least 0.90, and verification at least 0.95. These are model confidence scores, not measured benchmark accuracy. Refund amounts must be explicit; a purchase price, shipping fee, ambiguous amount, or unrecognized phrasing does not satisfy the refund gate. Other policy/evidence/upset-customer gates also apply.

Only new messages from activation are scanned; the cursor persists across restarts in the same delivery mode. Switching from draft mode to send mode starts a new activation boundary. Keep the database/state files: deleting them discards duplicate protection and scan history. Pausing is coordinated with sending; an in-flight send may finish before pause is confirmed. Uncertain sends require checking Sent and the original conversation before manual recovery.

After updating the agent code, stop the running server with Ctrl+C and start it again to load the changes. The flexible subject update rescans unprocessed messages since the original activation; previously handled messages are not sent again. Each poll overlaps the previous five minutes to catch recent messages that Gmail indexed late.

Use dashboard **Pause / Resume**, inspect the original email and evidence, and mark human-reviewed cases handled. Logs persist under `runtime/gmail/agent.jsonl` and `runtime/email.sqlite3`. The dashboard and worker remain active while the command runs and your computer is awake. Ctrl+C stops them.

## Watch terminal telemetry

The server terminal prints timestamped JSON events immediately. In a second terminal, from this checkout, run:

```sh
tail -n 30 -f runtime/gmail/agent.jsonl
```

`poll_started` confirms each check began. `poll_completed` shows processed, sent, human-review and skipped counts plus total elapsed milliseconds; `processed: 0` means no new unprocessed mail was handled that cycle. After processing, `model_call` reports each stage's model, input/output tokens, provider-reported USD cost, latency, and error code. `sent` and `human_review` include confidence scores, total model cost/latency, and decision reasons. Unknown costs remain `null`. `agent_error` reports a safe failure code. Email bodies, model prompts, API keys, and OAuth tokens are not included in this telemetry.

## Prepare locally before recording

Run these commands in an ordinary terminal from this checkout. The base agent needs Python 3.9+, while Python 3.11 is recommended for the optional Google OAuth libraries.

```sh
cd /Users/pranavj/Projects/email
python3.11 -m venv .venv
.venv/bin/python -m pip install 'google-auth-oauthlib>=1.2' 'google-auth[requests]>=2.0'
.venv/bin/python -m unittest discover -v
.venv/bin/python -m email_agent check
```

If you rename the project directory, adjust the `cd` command and recreate the virtual environment there. The `check` command should show your OpenRouter key is configured. Real Gmail/model calls need internet access and use your configured API providers.

## Set up Google authorization

Follow Google's [Python Gmail quickstart](https://developers.google.com/workspace/gmail/api/quickstart/python) to create the testing application:

1. Create or select a project in [Google Cloud Console](https://console.cloud.google.com/).
2. Enable **Gmail API** for that project.
3. Configure **Google Auth Platform → Branding** with an app name such as `Northstar Email Demo` and your contact email.
4. Under **Audience**, use the appropriate audience for your account. For a personal Gmail demo, choose **External**, keep the app in testing, and add the Gmail account you will connect as a test user. Workspace internal apps depend on your organization's account settings.
5. Under **Clients**, create an OAuth client with application type **Desktop app**. Download its JSON file.
6. Create `runtime/gmail/` and save that file as `runtime/gmail/credentials.json`.

```sh
mkdir -p runtime/gmail
chmod 700 runtime/gmail
```

Keep the OAuth client and tokens local. `runtime/`, the standard credential filenames, and `.env` are ignored by Git. Complete authorization before starting the screen recording:

```sh
.venv/bin/python -m email_agent gmail auth
```

Google opens a browser sign-in/consent flow and redirects to a temporary local loopback listener. Choose the Gmail mailbox that will receive the demo emails. Complete consent yourself. The terminal prints the connected account, and the token is saved privately to `runtime/gmail/token.json`.

The requested scopes are `gmail.readonly` and `gmail.compose`. Google grants mailbox-wide reading and draft management through these scopes; `gmail.compose` also permits sending. One-shot processing creates drafts; active mode sends only with the explicit `--send` flag and all gates passing. Its local filters restrict processing to your subject prefix and, unless you explicitly choose fictional any-sender mode, your configured sender. The OAuth flow uses Google's official SDK and PKCE. [Google OAuth documentation](https://developers.google.com/identity/protocols/oauth2/native-app)

Test-mode authorization can expire or be revoked. If connection fails, check the account/test-user access and run `gmail auth` again. Do not bypass Google or browser security warnings; use the documented Google setup or your Workspace administrator's approved app.

## Link fictional orders to your demo sender

Pick an address you control as the customer sending the test email. It may be your connected Gmail address for a self-email demo, or a second address you control. Enter the actual sender address below:

```sh
.venv/bin/python -m email_agent gmail init --customer-email 'YOUR_DEMO_SENDER@gmail.com'
```

This copies the fictional source catalog into `runtime/gmail/company.json` and binds its sample orders to that sender. Your address stays in ignored local configuration. It does not modify the original fixture catalog, access real orders, or change your Google account. If you intentionally change the demo sender later, repeat with `--force`; existing delivery records remain intact.

## Test the success path

In Gmail, send a new message to the connected mailbox. Use the configured customer address as the sender:

```text
Subject: [Northstar Demo] Order NS-1001

Hi,
Where is my order?

--
Alex
Sent from my iPhone
```

Wait until it appears in **Inbox**, then run:

```sh
.venv/bin/python -m email_agent gmail once --limit 2
```

The command processes a small batch of Inbox messages matching `[Northstar Demo]` and your configured sender. The exact prefix and sender are checked again locally. Messages outside these filters, drafts, and recognized automated mail are skipped. Attachments and ambiguous headers require review.

An eligible email produces `DRAFT CREATED`. The terminal shows the cleaned ask, extracted fields, cited reply, cost, latency, and draft ID. Open the original conversation or **Drafts** in Gmail to see the reply. The draft includes the original `threadId`, matching subject, `In-Reply-To`, and `References`, following [Gmail's threading requirements](https://developers.google.com/workspace/gmail/api/guides/threads).

The expected status reply says fictional order NS-1001 shipped on October 30, 2026 and includes its recorded fictional tracking URL. The real model may escalate if uncertain; inspect the reason rather than claiming the success path worked.

## Test the escalation path

Send a second new email from the same customer address:

```text
Subject: [Northstar Demo] NS-1002 refund

I am furious. Refund my $49.00 now! This Desk Lamp is unacceptable.
```

```sh
.venv/bin/python -m email_agent gmail once --limit 2
.venv/bin/python -m email_agent gmail review
```

Expected result: `HUMAN REVIEW`, an explanation such as `customer_upset`, and no reply draft for this message. The review command includes the original text, extracted details, and any available evidence from the pipeline.

Repeated processing of one Gmail message returns its saved state and does not create another draft. Distinct Gmail message IDs are processed independently even if their text matches. Keep the same database for your Gmail demo; changing `--database` resets this duplicate protection. For another recording take, send new tagged test emails.

If draft creation times out or has an uncertain response, the state becomes `draft_uncertain` or remains `draft_pending`. The command does not automatically create another draft. Inspect the original thread and Gmail Drafts before taking any recovery action. Pending/interrupted processing also appears under `gmail review`. For a specific unprocessed message, use `gmail once --message-id GMAIL_MESSAGE_ID`; all demo filters still apply.

This is a small-batch recording tool, not a continuously running production inbox worker. It scans a bounded batch, does not mark messages read, and does not apply Gmail labels. For a larger backlog, select individual message IDs. Sender allowlisting is a demo filter, not proof of customer identity. A production integration needs authenticated identity checks, delivery recovery, monitoring, and real company records.

## Capture a 60–90 second screen recording

Arrange Gmail and your terminal side by side. Finish Google sign-in before recording, keep credential files closed, and show only the demo conversation. On macOS, press **Shift–Command–5**, choose **Record Selected Portion**, select the two windows, and use **Options → Microphone** for narration. Start recording. Stop with the menu-bar Stop control or **Control–Command–Escape**. [Apple recording instructions](https://support.apple.com/en-us/102618)

| Time | On screen | Suggested narration |
| --- | --- | --- |
| 0–10 seconds | The tagged order-status email in Gmail | “This is a real Gmail message asking about a fictional order.” |
| 10–30 seconds | Run `gmail once` and show extraction | “The agent removes the signature, extracts the request, and checks company records.” |
| 30–50 seconds | Open the generated draft in Gmail | “The reply uses approved source facts, cites the records, and passes a separate verification step.” |
| 50–75 seconds | Process the upset-customer email; show review output | “When the customer is upset, the agent leaves a human handoff instead of preparing an automatic reply.” |
| 75–90 seconds | Terminal metrics or the live evaluation report if available | “Models are configurable, and every email records model cost and latency.” |

Introduce it as a **Gmail-connected prototype with fictional company records and draft delivery**. The automated test suite verifies pipeline behavior with scripted API responses. Claim real model accuracy only after a completed live evaluation. No screen-recording file has been produced until you actually start, stop, and save a recording.
