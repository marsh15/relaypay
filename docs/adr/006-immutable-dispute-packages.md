# ADR 006: Immutable, digest-bound dispute packages

Status: accepted for v0.12.0.

RelayPay stores every draft as a new PostgreSQL row and freezes each submission package into exact
ZIP bytes with a canonical manifest, per-file SHA-256 digests, and an HMAC signature. Approval binds
the package digest, not a mutable draft. Editing evidence or response text invalidates prior packages
and approvals; approved bytes are never regenerated or replaced.

Submission persists a stable key and `SENT` state before network I/O. A lost response becomes
`AMBIGUOUS`; recovery performs status lookup only and never repeats the mutation. PostgreSQL remains
authoritative. The synthetic network is an adapter, not a source of case or approval truth.

This costs database capacity (packages are capped at 20 MiB and attachments at 5 MiB) but provides
byte-stable replay, auditable maker-checker control, and a defensible one-external-effect invariant.

**Amended 2026-12-25.** A package carried only the draft's text, so whoever decided the dispute had to take
its facts on trust. It now holds `response.html`, which adds the disputed amount, the payment, what the
provider signed about each finished operation with the SHA-256 of that answer, and the cited evidence, and
`payment-evidence.json` with the same operations and their journals. Both are built from the draft, the
case and finished operations only, so freezing an unchanged draft again gives the same bytes. After a refund
it gives a new package, which withdraws the one before it: a case has at most one package that can be approved
or sent. The evidence itself is fixed when an operator records the dispute, before anybody drafts an answer.

Once a package may have been sent, nothing replaces it: the case takes no other draft, package or decision until
the network says that it does not have it. Asking the network needs no approval, and its answer is what is stored.
