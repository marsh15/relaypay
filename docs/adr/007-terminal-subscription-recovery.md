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
other retry for the same case is sent.
