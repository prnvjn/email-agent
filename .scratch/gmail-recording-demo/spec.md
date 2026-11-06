# Gmail screen recording demo

Status: implementation verified offline; Google client/sign-in required

## User decisions

- Record the running agent's screen, rather than generate a video.
- Use Gmail with the user's own demo email address.
- Continue using fictional company records.

## Behavior

- Add an optional Gmail connector with Google Desktop OAuth and private local credentials.
- Read only Inbox messages with the exact demo subject prefix and configured sender; independently check those filters after Gmail search.
- Copy the fictional source catalog locally and bind its sample orders to the configured demo sender. Do not alter the original fixture catalog or real orders.
- Process messages through the existing evidence-grounded pipeline and independent verification.
- Create an unsent draft in the original Gmail conversation for ready replies. Preserve thread ID, original subject, and RFC reply headers. There is no automatic send command in this demo.
- Save human handoffs for escalations, attachments, ambiguous headers, and operational failures. Skip unrelated or automated emails.
- Persist mailbox/message IDs, claim work atomically, and record draft-pending state before remote creation. Never automatically retry uncertain draft creation.
- Present extraction, cited reply, cost, latency, and handoff reason in a readable terminal output.
- Provide exact Google setup instructions, test emails, recording controls, and a 60–90 second narration plan.

## Validation

The complete Gmail-message-to-draft/handoff interface is covered with scripted external Gmail/model API responses: threading, deduplication, uncertain writes, sender/subject filters before body validation, attachments, Reply-To overrides, distinct identical-text messages, model outages with retained evidence, and ambiguous mixed MIME bodies. Normal plain/HTML alternatives remain supported. Review findings were fixed with regression tests; both review axes confirmed resolution.

## External dependencies

- Google OAuth Desktop client JSON and local user sign-in have not been provided.
- Google's OAuth SDK install was blocked by the sandbox's package-registry connection; permission request is pending. Offline integration tests use scripted external responses, not an authenticated mailbox.
- The user will start/stop the actual screen recording locally after setup and a successful live rehearsal.
