# Terminal subscription recovery suppresses every later action

Status: accepted for v0.13.0. A recovery case owns all of its payment retries, messages, and timers;
payment success, opt-out, policy expiry, a non-retryable failure, or exhausted attempts terminates
the case and atomically suppresses every action that has not been sent. Provider calls still occur outside the
transaction: a send-before-network action record is the recovery fence, and any ambiguous or
crash-reclaimed action performs status lookup only. This favors a missed synthetic recovery action
over the harder-to-detect harm of a duplicate payment or unwanted message.

**Amended 2026-12-22.** Closing a case no longer cancels an action that was already sent. Its charge
or message may have taken effect, so it stays `EXECUTING` or `AMBIGUOUS` and the worker keeps
looking it up. A charge found to have succeeded marks the invoice paid, while the case keeps the
outcome it closed with. A "not found" ten minutes or more after the case closed proves the send never
took effect, and the action becomes `CANCELLED`. Every writer locks the case before the action, so an
opt-out either stops a send or finds it already in flight. While one payment retry is unresolved, no
other retry for the same case is sent. A decline whose code RelayPay does not know is recorded
without a classification and closes the case. Because the recovery network's "not found" is unsigned and
held in memory, it settles an action only after the case closes, so a retry that never reached the
network also holds back the case's later retries until then: the chosen side of the trade-off, a
missed retry rather than a second charge.

**Amended 2026-12-25.** After a stopped worker or a late answer, several retries or messages of one
case can be overdue together. Sending one now holds the others to their policy gap, counted from
that send, and an action that would then fall outside the recovery window is cancelled with
`POLICY_EXPIRED`. A cancelled action keeps its reason. A decline with a code the policy does not
retry cancels the case's retries but not its messages, and a hard decline closes the case, whether
the charge was recovery's own or one the merchant reports. An attempt reported as
`TRANSPORT_UNKNOWN` can be resolved once, by a verified failure or a verified success. Until then no
retry of that invoice is sent, because the attempt may have charged the customer. A subscription
becomes `RECOVERED` only when none of its other open cases still has an unpaid invoice. A sender that
was suspended after recording its send looks up instead of sending
([ADR-011](011-signed-not-found-is-proof-of-absence.md)). A success that arrives for an action already
settled as never sent, or for an invoice already paid, is written to the audit log.
