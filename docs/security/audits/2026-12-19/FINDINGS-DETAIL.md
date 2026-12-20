# Confirmed findings: full detail (December 19-20, 2026)

Medium, high and critical confirmed records, copied from `findings.json`. All principals and resources are dummy fixtures in a throwaway database.

## Organisation admin can enrol any existing user of another tenant, locking them out of console login and disclosing their identity

Fingerprint: `identity/service.py:set_membership-global-user-enrolment`. Severity: medium. Status: fixed in 22f9cc6.

PUT /api/admin/v1/memberships passes the caller's organisation and a caller-chosen role to set_membership, which looks the target up by e-mail in the global users table with no organisation predicate and inserts an ACTIVE membership in the caller's organisation. No invitation, consent or platform-admin check applies. An ORGANISATION_ADMIN of any tenant can therefore (1) tell registered from unregistered e-mails (404 versus 200), (2) read the foreign user's e-mail and display name in GET /api/admin/v1/memberships, and (3) give that user a second ACTIVE membership that only the attacker's organisation can change. issue_session refuses a login with more than one ACTIVE membership and no organisationId (409 ORGANISATION_CONTEXT_REQUIRED), and the console login form posts only e-mail and password, so the target can no longer sign in through the console (the API login with organisationId still works). I reproduced steps 1-3 in the sandbox against the migrated throwaway database with dummy tenants. The console behaviour comes from reading login-form.tsx, not from running it. Lockout of a PLATFORM_ADMIN user follows from the same code path but was not exercised.

### Trace

1. **entrypoint** `apps/api/routes/admin.py:755` (put_membership): Session plus CSRF request with {email, role, status} is passed straight to set_membership.
2. **propagation** `packages/relaypay/identity/service.py:124` (set_membership): After require_organisation_admin, the user is selected by normalised e-mail from the global users table with no organisation predicate; a missing user gives 404, an existing foreign user continues.
3. **propagation** `packages/relaypay/identity/service.py:137` (set_membership): No membership exists in the caller's organisation, so an ACTIVE OrganisationMembership with the caller-chosen role is inserted.
4. **propagation** `apps/api/routes/admin.py:741` (get_memberships): The membership list returns the foreign user's e-mail and display name to the caller.
5. **sink** `packages/relaypay/identity/security.py:137` (issue_session): More than one ACTIVE membership and no organisationId is refused with ORGANISATION_CONTEXT_REQUIRED (409); the console login posts only e-mail and password.

Evidence:

- `agents/p3-v01/artifacts/evidence/identity-membership.txt:4`: Independent run: unknown e-mail gives RESOURCE_NOT_FOUND; org A's admin enrols the org B user (OK, VIEWER); org A's list shows the victim's e-mail and display name; the victim's login without organisationId then returns ORGANISATION_CONTEXT_REQUIRED 409 and succeeds only with org B's id.
- `packages/relaypay/identity/service.py:124`: Global user lookup by casefolded e-mail with no organisation binding.
- `packages/relaypay/identity/models.py:58`: users.email_normalized is globally unique, so the e-mail is a cross-tenant key and users are not tenant-owned.
- `apps/console/app/login/login-form.tsx:21`: Console login body contains only e-mail and password; no organisationId is sent.
- `apps/api/routes/admin.py:179`: MembershipUpdate accepts any e-mail string and any membership role, with no invitation field.

### Principal and input

ORGANISATION_ADMIN of organisation A, a different tenant from the victim.

Payloads:

- `set_membership(session, principal=<org A ORGANISATION_ADMIN SESSION>, email='nobody-<tag>@example.test', role='VIEWER', status='ACTIVE')`
- `set_membership(session, principal=<org A ORGANISATION_ADMIN SESSION>, email='v-<tag>@example.test', role='VIEWER', status='ACTIVE') # user whose only membership is org B`
- `issue_session(session, email='v-<tag>@example.test', password=<victim password>) # no organisation_public_id`

Bounded instructions:

1. In the sandbox with the throwaway migrated database, create dummy organisations A and B, an admin in A and a VIEWER user whose only membership is B; confirm the victim logs in without an organisation id.
2. As org A's admin call set_membership for an unknown e-mail, then for the victim's e-mail, then list org A's memberships.
3. Repeat the victim login without organisationId and then with org B's id. Stop.

### Observed result

Unknown e-mail: RESOURCE_NOT_FOUND 404. Victim e-mail: OK, role VIEWER. Org A's membership list contains the victim's e-mail, display name 'Victim Display Name', VIEWER, ACTIVE. Victim login before: OK; after, without organisationId: ORGANISATION_CONTEXT_REQUIRED 409; with org B's id: OK.

Invariant: An organisation administrator should manage only users who belong to the organisation or have accepted an invitation to it. Adding an account that exists elsewhere should need the user's acceptance or a platform operator, an unknown and a foreign e-mail should be indistinguishable, and a second membership must not block the user's sign-in.

### Conditions

- (authentication_level) Attacker holds a valid ORGANISATION_ADMIN session in any organisation and a CSRF token.
- (data_state) Attacker knows the target's e-mail; the target has exactly one ACTIVE membership elsewhere and no membership in the attacker's organisation.
- (system_configuration) The target signs in through the console, whose login form sends no organisationId; API login with organisationId still works.

### Remediation

Stop letting an organisation admin attach arbitrary global users: require the user's acceptance (an invitation row) or PLATFORM_ADMIN for a user who has no membership in the caller's organisation, and return the same neutral answer for unknown and foreign e-mails. Also let sign-in succeed for a multi-organisation user (return the allowed organisations after the password check, or add an organisation selector to the console form) so a second membership cannot block login. Add regression tests that an org A admin enrolling a user whose only membership is org B is refused and leaves B's login unchanged, and that unknown and foreign e-mails are indistinguishable.

Proposed change in `packages/relaypay/identity/service.py` (the shipped fix may differ; see the status above):

```python
    user = session.scalar(select(User).where(User.email_normalized == email.strip().casefold()))
    membership = None if user is None else session.scalar(
        select(OrganisationMembership)
        .where(
            OrganisationMembership.organisation_id == principal.organisation_id,
            OrganisationMembership.user_id == user.id,
        )
        .with_for_update()
    )
    if membership is None and principal.platform_role != "PLATFORM_ADMIN":
        # Org admins manage existing members only; unknown and foreign e-mails get one answer.
        raise RelayPayError(code="FORBIDDEN", message="Permission denied", http_status=403)
    if user is None:
        raise not_found("User")
```


Confidence: high. The membership insert, listing and 409 login behaviour were reproduced against the real service functions on a migrated database with dummy tenants. The console form was read from source and not executed (no Node runtime).

## A single poller tick runs an entire tenant-submitted reconciliation run inline, starving recovery, payouts and webhook delivery for all tenants

Fingerprint: `relaypay/worker-poller-unbounded-reconciliation-run-per-tick`. Severity: medium. Status: fixed in 6f9c3fc and tightened in the audit-record commit: the worker matches in 5,000-row chunks and hands a run back once a 2-second tick budget is spent.

The worker is one sequential scheduler. An ORGANISATION_ADMIN can create an algorithm-2 reconciliation run through the streamed statement import (up to 512 MiB / 10M items). run_reconciliation_batch claims up to 10 runs and complete_chunked_reconciliation then processes every 50,000-row chunk and the missing-provider chunks to completion inside the same poll_once call, with no time or chunk budget per tick. While it runs, tasks later in SCHEDULE_SECONDS order (payout dispatch, subscription recovery, authorization expiry, PSP event application and the outbox drain) wait, and provider recovery and webhook delivery wait for the whole tick on every other pass. Independent sandbox check on the throwaway database: one run_reconciliation_batch call took 3.3 s for 6,000 rows, 10.7 s for 20,000 rows and 47.2 s for 60,000 rows (a 50,000-row chunk took 39.5 s); the hunter measured 69.7 s for 120,000 rows. Cost grows with rows and a statement can carry up to 10M, so the full-scale duration is extrapolated, not run.

### Trace

1. **entrypoint** `apps/api/routes/admin.py:844` (post_streamed_statement_import): An ORGANISATION_ADMIN streams a CSV of up to 512 MiB into a streamed statement import (session plus CSRF only, no quota).
2. **propagation** `packages/relaypay/reconciliation/scale.py:376` (_import_streamed): Persists up to 10M statement_items and creates a PENDING algorithm-2 ReconciliationRun with no per-organisation quota or concurrent-run limit.
3. **propagation** `apps/worker/poller.py:175` (poll_once): Runs every due task inline in one loop; reconcile_statements is due every 1 s and later tasks wait for it.
4. **propagation** `packages/relaypay/reconciliation/service.py:700` (run_reconciliation_batch): Claims up to 10 runs per tick and processes each synchronously via process_reconciliation_claim (service.py:677).
5. **sink** `packages/relaypay/reconciliation/scale.py:809` (complete_chunked_reconciliation): Loops over all 50,000-row item chunks (line 836) and missing-provider chunks (line 853) to completion, renewing its lease each chunk and never yielding to the scheduler.

Evidence:

- `apps/worker/poller.py:58`: Other tasks are explicitly capped per tick (OUTBOX_DRAIN_CAP, INBOUND_CLAIMS_PER_BATCH with a comment that unbounded drains starve the safety tasks); reconciliation has no equivalent.
- `packages/relaypay/reconciliation/scale.py:53`: CHUNK_ORDINALS 50,000, MAX_STREAMED_BYTES 512 MiB and MAX_STREAMED_ITEMS 10,000,000 define the accepted workload; no per-tick or per-organisation bound.
- `apps/worker/poller.py:175`: The task loop calls each runner synchronously; a long reconcile_statements run delays every later task.
- `agents/p3-v06/artifacts/evidence/recon-batch-per-tick-shape.txt:1`: Independent sandbox run: one call took 3.76 s (3,000 rows), 3.33 s (6,000), 10.73 s (20,000) and 47.20 s (60,000, chunks 39.53 s and 7.49 s), run COMPLETED with mismatch_count equal to the row count.
- `agents/w3-h02/artifacts/evidence/recon-batch-blocks-tick-120000.txt:1`: Hunter run: 69.69 s for 120,000 rows over 3 chunks.

### Principal and input

A tenant organisation administrator submitting streamed statement imports for their own environment.

Payloads:

- `CSV statement with header providerItemId,stableKey,operationKind,amount,currency,status,occurredAt followed by N rows i<k>,unknown-<k>,AUTHORIZE,100,INR,SUCCEEDED,<in-period ISO timestamp>, N = 20000 and 60000`

Bounded instructions:

1. In the sandbox with the throwaway database, create a dummy organisation and import the CSV with scale.import_streamed_statement_as_system (the same _import_streamed code as the admin route).
2. Call service.run_reconciliation_batch(factory) once, as the poller's reconcile_statements task does, and time it.
3. Command: python3 tools/sandbox_run.py --agent p3-v06 --net db --timeout 200 -- /scratch/v_recon.py 60000

### Observed result

N=20000: the single batch call took 10.73 s; N=60000: 47.20 s over two item chunks (39.53 s and 7.49 s); both runs COMPLETED with one mismatch per row. The poller loop made no other progress during the call.

Invariant: Each periodic task does bounded work per tick so safety tasks such as provider recovery and payout dispatch keep their 1 s cadence regardless of how large one tenant's statement is.

### Conditions

- (authentication_level) An authenticated operator session in any tenant organisation, plus a CSRF token.
- (authorization_role) ORGANISATION_ADMIN in a tenant organisation with an active environment.
- (system_configuration) A single poller process serves the whole platform (compose service poller); an upstream body limit below 512 MiB would reduce the per-run size but not remove the effect, since repeated uploads with new source references queue more runs.
- (data_state) Statement rows need not match any operation; unmatched rows become mismatches, the costly path measured.

### Remediation

Give reconciliation a per-tick budget and make the unit of work small enough for that budget to mean something. Process at most a fixed wall-clock budget (or one small chunk) per claim, then yield: commit the chunk, release the lease immediately (set lease_expires_at to now) so the next due tick re-claims the run and resumes from progress_ordinal, and do not report the run as completed. Reduce the per-tick chunk size well below 50,000 rows, because one 50,000-row chunk alone took about 39.5 s in the sandbox, so merely limiting a tick to one existing chunk would still stall every other task for tens of seconds. Claim runs fairly across organisations (the claim query orders only by created_at, so one organisation's queued runs run first) and cap open runs and queued rows per organisation. Consider running reconciliation in its own worker process so it cannot delay payout, recovery and delivery tasks. Add a regression test that a run with several chunks is advanced a bounded amount per poll_once call and that a payout task scheduled after it runs in the same tick.

Proposed change in `packages/relaypay/reconciliation/service.py` (the shipped fix may differ; see the status above):

```python
# Illustrative sketch of the intended change; not applied or tested.
TICK_BUDGET_SECONDS = 0.5

def run_reconciliation_batch(factory, *, limit=10, lease_seconds=30, budget_seconds=TICK_BUDGET_SECONDS):
    deadline = time.monotonic() + budget_seconds
    completed = 0
    for _ in range(limit):
        if time.monotonic() >= deadline:
            break
        claim = claim_reconciliation_run(factory, lease_seconds=lease_seconds)
        if claim is None:
            break
        if process_reconciliation_claim(factory, claim, deadline=deadline):
            completed += 1
    return completed
```

Proposed change in `packages/relaypay/reconciliation/scale.py` (the shipped fix may differ; see the status above):

```python
# Illustrative sketch of the intended change; not applied or tested.
TICK_CHUNK_ORDINALS = 2_000  # a 50,000-row chunk alone took ~39 s in the sandbox

def complete_chunked_reconciliation(factory, run_id, lease_token, *, chunk_ordinals=TICK_CHUNK_ORDINALS, lease_seconds=30, stop_after_chunks=None, deadline=None) -> bool:
    ...
    # after each committed chunk, in both the item loop and the missing-provider loop:
    chunks += 1
    if (stop_after_chunks is not None and chunks >= stop_after_chunks) or (
        deadline is not None and time.monotonic() >= deadline
    ):
        _release_lease(factory, run_id, lease_token)  # set lease_expires_at = now() so the next tick resumes the RUNNING run
        return False  # yielded, not completed: the caller must not count it as completed
```


Confidence: medium. Per-tick blocking and growth with row count were reproduced locally on a 1-CPU sandbox, and the scheduler loop was read from source; the duration at 512 MiB is extrapolated and deployed upstream limits are not source-visible.

## Tenant-supplied providerAttemptId can collide with a server-generated retry key and permanently fail the shared recovery batch

Fingerprint: `subscriptions/recurring-attempt-provider-attempt-id-global-key-poisons-recovery-batch`. Severity: medium. Status: fixed in 22f9cc6 (reserved recovery: prefix, per-action isolation).

recurring_payment_attempts.provider_attempt_id is globally unique. The admin failure-intake route lets an operator choose any providerAttemptId of 1-128 characters, and the recovery executor later stores the server-generated key recovery:<case public id>:action:<n> in the same column. An operator who plants an attempt whose id equals the stable key of one of their own scheduled PAYMENT_RETRY actions makes that action's execute transaction fail with an unhandled IntegrityError. run_recovery_action_batch catches only RelayPayError, so the shared worker batch aborts every tick at that head-of-line action and every later-due action of every tenant is starved until the poisoned case expires or is terminated. Re-verified locally: IntegrityError on three consecutive ticks, the victim's retry stayed SCHEDULED, and a control run without the planted attempt executed and recovered the victim's case.

### Trace

1. **entrypoint** `apps/api/routes/admin.py:1690` (post_recurring_failure): Operator session with workflows:write posts providerAttemptId (RecurringFailureCreate, admin.py:269-274: min 1, max 128, no format or prefix check) and a TRANSPORT_UNKNOWN outcome, which opens no case.
2. **propagation** `packages/relaypay/subscriptions/intake.py:178` (consume_recurring_payment_failed): Passes the caller-supplied provider_attempt_id to record_payment_attempt after scope and invoice lookups.
3. **propagation** `packages/relaypay/subscriptions/service.py:191` (record_payment_attempt): Looks the id up table-wide, finds none, and inserts a RecurringPaymentAttempt with the attacker's chosen provider_attempt_id.
4. **propagation** `packages/relaypay/subscriptions/models.py:88` (RecurringPaymentAttempt): UniqueConstraint on provider_attempt_id alone, with no organisation or environment column.
5. **propagation** `packages/relaypay/subscriptions/service.py:319` (open_recovery_case): Server-generated stable_key recovery:<case public id>:action:<sequence>; the case id is returned by the tenant's recovery-case list and the sequence is deterministic.
6. **propagation** `packages/relaypay/subscriptions/execution.py:347` (execute_payment_action): Inserts RecurringPaymentAttempt(provider_attempt_id=prepared.stable_key) with no conflict handling, so the commit raises IntegrityError and rolls back, leaving the action EXECUTING.
7. **sink** `packages/relaypay/subscriptions/execution.py:429` (run_recovery_action_batch): Catches only RelayPayError; the IntegrityError aborts the batch and the same earliest due action (EXECUTING included, ordered by scheduled_for across all tenants) is selected again on the next tick.

Evidence:

- `packages/relaypay/subscriptions/models.py:88`: Table-wide unique constraint on provider_attempt_id.
- `packages/relaypay/subscriptions/execution.py:392`: Candidate query spans all tenants, includes EXECUTING and AMBIGUOUS actions, orders by scheduled_for and takes one row.
- `apps/worker/poller.py:184`: Task exceptions are logged and the task reruns on its 1 s schedule with no quarantine or backoff.
- `apps/api/routes/admin.py:1753`: get_recovery_cases lists the tenant's own case ids, so the stable key can be constructed.
- `agents/p3-v04/artifacts/evidence/check-poison.txt:1`: Independent local run: planted attempt accepted with no case; three consecutive ticks aborted with IntegrityError; attacker retry stayed EXECUTING and the victim's retry and case stayed SCHEDULED.
- `agents/p3-v04/artifacts/evidence/check-control.txt:1`: Control run without the planted attempt: both retries executed and the victim case reached RECOVERED.

### Principal and input

Operator of tenant A with workflows:write; victims are any tenants whose recovery actions are due after the attacker's planted action.

Payloads:

- `POST .../subscription-invoices/{invoice1}/failures providerAttemptId='prov-1' providerCode='INSUFFICIENT_FUNDS' outcome='VERIFIED_FAILED' -> case rcy_X with PAYMENT_RETRY at sequence 2`
- `POST .../subscription-invoices/{invoice2}/failures providerAttemptId='recovery:rcy_X:action:2' providerCode='TRANSPORT_UNKNOWN' outcome='TRANSPORT_UNKNOWN' -> 202 LOOKUP_REQUIRED`

Bounded instructions:

1. In the sandbox against the throwaway database, create attacker and victim tenants, each with a case, using service functions directly.
2. For the attack run, post a TRANSPORT_UNKNOWN event on a second attacker invoice whose providerAttemptId equals the attacker action's stable key.
3. Call run_recovery_action_batch three times with now two days after case start and print action statuses; repeat without the planted attempt as control.

### Observed result

Planted attempt accepted. Ticks 1-3 each aborted with sqlalchemy.exc.IntegrityError, the attacker retry stayed EXECUTING and the victim's PAYMENT_RETRY and case stayed SCHEDULED. Control: both retries EXECUTED and the victim case became RECOVERED. Output: agents/p3-v04/artifacts/evidence/check-poison.txt and agents/p3-v04/artifacts/evidence/check-control.txt

Invariant: A tenant's input must not be able to make a server-owned write fail, and one tenant's failing action must not block the shared recovery queue. Provider attempt ids should be namespaced by organisation and environment, and a failing action should be quarantined or skipped for the rest of the batch.

### Conditions

- (authentication_level) Authenticated, CSRF-valid operator session in any tenant; no cross-tenant identifier is needed.
- (authorization_role) workflows:write, held by ORGANISATION_ADMIN and OPERATIONS_ANALYST.
- (data_state) The attacker owns a subscription with a case holding a SCHEDULED PAYMENT_RETRY action (retryable code such as INSUFFICIENT_FUNDS) and a second invoice to post the colliding TRANSPORT_UNKNOWN event.
- (timing_dependency) Takes effect once the planted action is due (first retry 24 h after case start) and lasts until the case expires (at most 14 days) or is terminated. Victim actions scheduled earlier than the head action still run.
- (environmental_dependency) The shared worker runs run_recovery_action_batch against one database, as poller.py does.

### Remediation

Namespace the key and isolate per-action failures: make uniqueness (organisation_id, environment_id, provider_attempt_id) through a migration, reserve the recovery: prefix so caller input cannot occupy it, and make run_recovery_action_batch catch every exception per action, record a backoff or quarantine state and exclude that action for the rest of the batch. Regression tests: a colliding providerAttemptId is rejected with 409 or 422, and a poisoned head action does not stop another tenant's later action.

Proposed change in `packages/relaypay/subscriptions/models.py` (the shipped fix may differ; see the status above):

```python
UniqueConstraint("organisation_id", "environment_id", "provider_attempt_id"),  # replaces UniqueConstraint("provider_attempt_id") via a new migration
```

Proposed change in `packages/relaypay/subscriptions/execution.py` (the shipped fix may differ; see the status above):

```python
except Exception:
    logger.exception("recovery_action_failed", extra={"action": public_id})
    quarantine_action(factory, public_id, now=timestamp)  # sets backoff and excludes it from this batch
    processed += 1
    continue
```


Confidence: high. Complete source trace plus an independent local run on dummy tenants with a control; the recovery network is the in-process deterministic class that the HTTP simulator wraps.
