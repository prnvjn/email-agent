# Domain Docs

This repo uses a single-context layout: `GLOSSARY.md` and `docs/adr/` at the repo root.

## Before exploring

- Read root `GLOSSARY.md` for domain vocabulary.
- Read ADRs in `docs/adr/` that touch the area you are about to work in.

If either is absent, proceed silently. Create domain documentation lazily through `/domain-modeling`, reached via `/grill-with-docs` or `/improve-codebase-architecture`, when terms or decisions are resolved.

## Use the glossary's vocabulary

Use domain concepts as defined in `GLOSSARY.md` in issue titles, refactor proposals, hypotheses, and test names. If a concept is missing, reconsider whether it belongs or note the gap for `/domain-modeling`.

## Flag ADR conflicts

If a proposal contradicts an existing ADR, identify the ADR and explain why reopening the decision is justified.
