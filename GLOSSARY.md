# Customer Email Support

Support for customers of a fictional company, using explicit example orders, products, and policies.

## Language

**Inbound email**:
A single customer message with a subject, sender, and raw body, which may include signatures, quoted messages, and legal boilerplate.

**Customer ask**:
The request expressed in the current inbound email, excluding signatures, quoted history, and legal boilerplate.

**Extracted detail**:
A detail supported by the inbound email. A detail that cannot be found has no value; it is never filled with a guess.

**Source record**:
An order, product, account, or policy record used as evidence for a reply. A customer's statement alone does not establish the company's order state or policy.

**Supported claim**:
A statement in a reply that can be traced to a source record or an extracted detail, without presenting a customer assertion as a verified company fact.

**Human handoff**:
A review item containing the customer's request, available evidence, and the reason an automatic reply was blocked.
_Avoid_: Silent failure
