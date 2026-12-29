# Unreleased changes since v2.0.0

`/api/v1` keeps its [frozen contract](../../contracts/openapi/api-v1-frozen.json). New routes and fields are
in v2 and the operator API.

## Money safety

- A process that was suspended after recording a send no longer sends when it wakes. The provider's "not
  found" may have failed the operation meanwhile, so it looks the operation up instead. The rule covers
  provider operations, payouts, recovery charges and messages, and dispute submissions
  ([ADR-011](../adr/011-signed-not-found-is-proof-of-absence.md)).
- Evidence that contradicts a finished result is kept, reported in the audit log and listed for operators.
  It also blocks a repeat: such a payout cannot be retried, and such a refund still counts against the capture.
- A new organisation can take its first payment. Its clearing account used to exist only in seed data.
- Subscription recovery does not charge an invoice while an earlier attempt may have succeeded, stops when the
  merchant reports a hard decline, and spreads overdue actions instead of sending them together
  ([ADR-007](../adr/007-terminal-subscription-recovery.md)).
- Four more invariants (20 in all) compare every finished operation and payout with its counterparty, every payout
  with its reservation, and every journal with the amount it books.
- Payments sent while the provider is unreachable settle themselves when it returns. RelayPay used to stop
  asking after about 18 seconds, and each one then waited for an administrator.
- Unresolved payouts are looked up less often the longer they wait, instead of every second.

## For merchants

- Customers and refunds can be read back, payment intents can be listed by status, and a refund returns its
  `merchant_refund_reference` ([API reference](../api/reference.md)).
- Every error has the documented envelope and a request id, including unknown routes and unexpected failures.
- The Python SDK covers customers, refunds and operations, and its errors can be copied and pickled. When no
  response arrives it raises its own `RelayPayConnectionError`, and the
  [SDK guide](../api/python-sdk.md#when-no-response-arrives) shows how to repeat the call safely.
- The SDK and `relaypay-reconcile` ship their type information (`py.typed`), so a type checker sees their types.

## For operators

- **Find a record:** the ID of a payment, of anything recorded about it, or of a case opens the page that holds it, and
  so does a merchant reference.
- **Review queue:** operations without a verified result, payouts that wait for the bank, and contradicted results,
  which a person closes with a note about what was done.
- **Disputes** can be recorded, with what the merchant knows, in the console or through the API. The package for the
  network now carries what the provider signed about the payment, and the network gets one answer to a dispute, never
  two ([ADR-006](../adr/006-immutable-dispute-packages.md)).
- **In the console:** retry a failed payout, revoke an API key, and see the amounts, people and payments that the
  lists used to leave out: what was captured, both sides of a mismatch, who did what, why a webhook failed.
- **Balances:** what each merchant account holds, its settlement, its fee versions and its balance entries.
- **Reconciliation runs:** status, counts and retry, and an honest answer to what an empty mismatch list means.
- Settlement questions name their merchant account, and a timing mismatch shows both times.
- An operations analyst can ask the provider again, work on mismatches, retry a reconciliation run and resolve a
  contradicted result. The first two used to need an administrator; the other two are new.
- The audit log also records subscription, dispute, recovery, risk and approval commands, and names who acted.
- The Scenario Lab and `make demo` no longer report a failed proof when the running poller delivers their event first.
- Development stacks seed an analyst, an approver and a viewer beside the Northstar administrator.
- Administrator commands that take an `Idempotency-Key` now honour it.
- One large reconciliation run, a provider or bank that never answers, or a row lock that is never released
  no longer holds back everything else the poller does.
- The poller has a health check, failed poller tasks are counted, and the API and the poller write their request,
  audit and error lines at `LOG_LEVEL` ([what to watch](../operations/observability.md#what-to-watch)).
- A secret that is refused at start-up is no longer printed in the log.

## Upgrading

1. Stop the API and the poller of the old version, back up PostgreSQL and apply the migrations: RelayPay `0042` to
   `0045`, commerce `0002`. `0045` only adds indexes, for the console lists. `0044` makes the poller ask again about operations that an earlier outage left in review.
   It also corrects disputes that were rejected, or drafted again after their answer was sent: the sent answer counts,
   and an operator can ask the network whether it arrived. Downgrading `0043` is refused once an unknown attempt has been
   resolved. Downgrading commerce `0002` deletes the links of failed payments.
2. `PROVIDER_NOT_FOUND_GRACE_SECONDS` below 60 now stops the service at start.
3. A repeated `merchant_refund_reference` answers `MERCHANT_REFUND_REFERENCE_CONFLICT` with the refund's id, not
   `COMMAND_CONFLICT`. Other new codes are in the [error catalog](../api/error-catalog.md).
4. A settlement `Idempotency-Key` used before the upgrade is not recognised after it, because those keys were hashed with
   the wrong secret. Repeating one starts a new run, which settles only what is still pending.
5. Analytics are version 2, so figures from before and after differ: an action that a payment made unnecessary is not
   invalid, a run that needed a person counts once, and only submitted dispute packages count as completed.
6. Alert on `relaypay_contradictions_total`, on `relaypay_worker_failures_total`, and on a poller that has stopped
   or hangs, as [observability](../operations/observability.md#what-to-watch) describes.
7. `LOG_LEVEL` takes effect now. The default, `INFO`, writes a line for each API request.
8. SDK code that catches `httpx` errors has to catch `RelayPayConnectionError` instead.
9. `OPERATIONS_ANALYST` members can do more than before (see above). Check who has the role.
10. The operator lists (`GET {E}/operations/{resource}`) refuse a query parameter they do not know. It used to be ignored.
11. `/docs` and `/redoc` are gone; they never loaded under the API's own security headers. `/openapi.json` stays.
