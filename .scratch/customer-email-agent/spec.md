# Customer email agent

Status: implementation verified; live evaluation pending network access

## Confirmed scope

Build a customer email agent for a fictional demo company. Each input contains one raw email body, subject, and sender. The company will have explicit sample orders, products, and policies so replies and evaluation answers have identifiable evidence.

## Required behavior

1. Remove signatures, quoted threads, and legal boilerplate while preserving the current customer ask.
2. Extract intent, order or account reference, product, quantities, dates, sentiment, urgency, and dollar amounts into a fixed schema validated by ordinary code. Missing fields are null. Never invent values.
3. Route deterministically to order status, refund, shipping, or product question. Unmapped requests receive a human handoff.
4. Retrieve the records needed to answer. Missing evidence blocks an automatic answer.
5. Draft using only retrieved facts and extracted details, with a record citation for each factual claim.
6. Independently verify the draft against those facts. Unsupported claims, low confidence, or an upset customer block sending and create a human handoff with a summary.
7. Deliver eligible replies in the customer's language and tone, under 150 words, with a clear next step and no filler apology.

Order numbers, dates, prices, and policies must never be invented. Replies must never promise an action outside policy. The requested capability is replying to emails; executing refunds or modifying orders is outside the stated scope.

## Evaluation and observability

- Twenty messy emails with independently specified correct extractions, answers, and escalation expectations.
- Measure extraction field accuracy, unsupported-claim rate (target zero), escalation precision, and reply quality.
- Use a cheap fast extraction model first and route low-confidence extractions to a frontier model.
- Record model usage, cost, and latency for each email.

## External dependency

- The local OpenRouter API key is configured. The implementation and 33 deterministic tests pass. The initial live smoke attempt was blocked by the sandbox's outbound network restriction; actual model metrics remain unmeasured until a live run completes.

## Decisions

- The user selected a fictional demo company rather than a real company.
- The user selected real model APIs.
- The user selected OpenRouter, suggested Gemma 4, and requested an LLM-agnostic implementation.
- Use a provider-neutral structured-generation interface. Configure the endpoint, API key environment-variable name, and separate fast/frontier/verification model IDs outside pipeline code.
- Default delivery is a local outbox and a durable human review queue, exposed through a command-line interface. No live customer mailbox is needed for the fictional demo.
- The user confirmed tests at both public interfaces: the complete email input/result and model-provider adapter.
- Compose replies from approved localized factual sentences, selected by the model and rendered with citations by code. This constrains style but creates a deterministic barrier against novel unsupported factual prose. A separate model checks completeness and relevance.
- English, Spanish, and French are supported by the fictional source records. Other languages receive a handoff.
- The user requested a commit, origin at `https://github.com/prnvjn/eamil-agent.git`, and the local directory name `eamil-agent`.
