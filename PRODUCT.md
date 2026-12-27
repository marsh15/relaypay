# Product

<!-- impeccable:product-schema 1 -->

## Platform

web

## Users

Primary: payment operators working a synthetic RelayPay tenant. They find a payment from the ID or
reference they were given, follow a capture through provider evidence, ledger journals and merchant
webhooks, clear the review queue, settle merchant balances and set fees, work recovery cases,
reconciliation mismatches, disputes and merchant risk reviews, and ask settlement questions.
They work at a desk for long sessions and need density, trustworthy numbers and fast traversal
between linked records.

Secondary: engineers and hiring reviewers evaluating the project in a short session. The console
must make the system's rigor legible to them through the same operator surfaces, not through a
separate marketing layer.

## Product Purpose

RelayPay is a synthetic, INR-only payment orchestration sandbox. It shows how a payment system
recovers when a provider commits a capture and the response is lost: it records the send before
calling the provider, recovers through a status lookup or verified webhook evidence, and
finalizes payment, ledger and merchant event in one PostgreSQL transaction. The console is the
operator surface over that evidence. Success means an operator can answer "what actually
happened, and is the money right?" for any record without leaving the console.

## Positioning

Evidence-first: every state the console shows is backed by immutable, cited records (provider
attempts, balanced journals, statement items, mismatch evidence versions).
The console distinguishes provider facts, internal financial facts and operator annotations, and
never presents an annotation as financial truth.

## Operating Context

Routes: Scenario Lab (lost-response proof), Payments and payment evidence, Ledger journals,
Operations workspace (merchant accounts, fee schedules, settlements, beneficiaries, payouts with retry,
provider operations, contradicted results, connectors, webhooks, dead letters, reconciliation, API keys
with revocation, audit logs, metrics), Balances (each account's balance, settlement, fee versions and entries), Settlement
questions and forecasts, Reconcile (offline seller CSV), Mismatches (reconciliation runs, then
acknowledge, resolve and re-record evidence), Review queue (operations and payouts without a verified
result, and contradicted results, which a person resolves with a note), Recovery cases, Disputes (recorded
by an operator, then maker-checker), Merchant risk reviews, Agent runs. Every page has *Find a record*.
Roles: an administrator does everything, an analyst works the queues and cases, an approver decides what
somebody else prepared, and developers and viewers read. Records are scoped by organisation and environment
(TEST and LIVE_LIKE). Session login with CSRF; a Next.js backend proxy to the FastAPI API.

## Capabilities and Constraints

- Domain terms in CONTEXT.md are binding (Statement Import, Mismatch, Acknowledgement,
  Resolution, Pending/Available Payable, Settlement Run, and so on).
- Synthetic data only; the UI must keep saying so without shouting.
- Amounts are INR minor units; identifiers are public prefixed IDs (pay_, jrn_, rsk_ ...).
- Strict CSP: self-hosted fonts and assets only, no external hosts.
- Existing Playwright and axe journeys define functional contracts (labels, roles, flows).

## Brand Commitments

The name "RelayPay" and the product terminology are binding. The previous visual identity
(logo mark, palette, typography) is explicitly replaceable.

## Evidence on Hand

Seeded tenants (Northstar, and a second tenant), deterministic simulators, the lost-response
scenario, reconciliation and merchant-balance demos. No real customers, testimonials or metrics
exist and none may be invented.

## Product Principles

1. Facts before narrative: show the evidence, then the interpretation.
2. Every number is traceable to the record that produced it.
3. Ambiguity is a first-class state, never hidden behind success or failure.
4. Operators move between linked records without losing context, and the ID of a payment record or case,
   or a merchant reference, leads to its page.

## Accessibility & Inclusion

WCAG 2.2 AA; the existing axe checks in the Playwright journeys must keep passing.
