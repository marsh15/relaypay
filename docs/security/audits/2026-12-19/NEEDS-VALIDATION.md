# Needs validation (December 19-20, 2026)

Prioritised leads without severity. Each names what is unresolved and how an owner can settle it: locally with a bounded fixture, or by observing a deployment fact. Never send audit traffic to a deployment.

## Status on 2026-12-23

The records below are kept as written. Their state after the December 23 completion pass:

| Record | Status |
| --- | --- |
| Streamed statement import spools before the role check | Fixed: role, CSRF, environment and reference are checked before the body is read |
| Unauthenticated login admits unbounded Argon2 work | Fixed: at most three password checks run at once, then `503 LOGIN_BUSY`. The burst was not run in a 512 MiB container |
| Edge budget charged to an unverified key prefix | Open. The Worker is not deployed; `docs/limitations.md` lists its limits |
| Edge drops webhooks after three retries | Accepted and documented in `docs/limitations.md` |
| Webhook admission creates state per caller-chosen event ID | Open. Limiting by connector would let an unauthenticated caller block a real sender, so it needs an ingress rule |
| Grafana built-in admin keeps its default password | Confirmed and fixed: with the old settings `admin:admin` returned the admin settings (200); with basic authentication disabled it is refused (403) and anonymous dashboards still load. Tested on Grafana 11.5.0; Compose pins 13.1.0 |
| Signed connector webhook accepted by other connectors | Open: depends on who can read and resend a signed request |
| Signed NOT_FOUND has no freshness value | Open: needs a provider contract change |
| Unauthenticated traffic evicts request-log rows | Open: depends on ingress limits |
| Connectors grow gauge series without bound | Open: the endpoint is off by default |
| Payout dispatch starvation by ambiguous attempts | Fixed in 22f9cc6 and 2a864ec |
| Timezone-naive WHOIS date aborts scoring | Fixed in a48cdd0 |
| Unmapped decline code aborts the recovery batch | Fixed: recorded as an unclassified decline, which closes the case |
| Risk review stays a PENDING shell | Fixed in a48cdd0 |
| Simulators read bodies with no cap | Fixed for the provider, bank, commerce and recovery-network services; merchant-site only serves reads |

## Streamed statement import spools and hashes the whole body before the organisation-admin check

Fingerprint: `admin-streamed-statement-import-spools-body-before-role-check`. Related change: 22f9cc6 checks the admin role before reading the body; the lead's verdict is unchanged.

POST /api/admin/v1/environments/{id}/statement-imports/stream accepts any authenticated session principal with a CSRF token, including DEVELOPER, OPERATIONS_ANALYST and APPROVER members who cannot import statements. The handler streams the full request body, up to 512 MiB, into a SpooledTemporaryFile (rolls to disk after 8 MiB) and hashes it; require_organisation_admin runs only afterwards inside import_streamed_statement, which then returns 403. Source confirms the ordering (admin.py:858-860 before scale.py:173 via the load() call). The hunter's sandbox run showed a DEVELOPER session's 12 MiB upload fully consumed and spooled before the 403, while an unauthenticated request consumed zero bytes. The attacker pays the bytes sent (no amplification) and the same spool is available to a legitimate organisation admin, so the finding is the reachable disk and connection use for lower-role members; whether that exhausts shared temp space is a deployment fact.

Claimed root cause: The role check lives inside the service function called after spooling; get_principal authenticates only the session, and the streaming-route exemption in BodyLimitMiddleware removes the generic 2 MiB cap so the 512 MiB cap is the only bound before authorisation.

### Trace

1. **entrypoint** `apps/api/routes/admin.py:844` (post_streamed_statement_import): Accepts any session principal; only require_csrf runs before the body is read.
2. **propagation** `packages/relaypay/body_limit.py:84` (BodyLimitMiddleware.__call__): Streaming route passes the body through uncapped except for a declared Content-Length over 512 MiB.
3. **propagation** `packages/relaypay/reconciliation/scale.py:96` (StreamedStatementHasher.write): Each block is hashed and written to the spool until the 512 MiB total is exceeded.
4. **sink** `packages/relaypay/reconciliation/scale.py:173` (import_streamed_statement): require_organisation_admin is evaluated only here, after the spool is complete, so a non-admin is rejected with 403 after the disk write.

Evidence:

- `apps/api/routes/admin.py:858`: SpooledTemporaryFile(max_size=8 MiB) is filled from request.stream() before any role check.
- `packages/relaypay/identity/service.py:22`: require_organisation_admin requires kind SESSION and role ORGANISATION_ADMIN but is not applied in the route or dependency.
- `apps/api/main.py:256`: get_principal authenticates the session cookie only and does not check the membership role.
- `packages/relaypay/reconciliation/scale.py:54`: MAX_STREAMED_BYTES is 512 MiB, the only bound on a non-admin caller's spool.
- `agents/w1-h13/artifacts/evidence/stream-preauth-spool.txt:1`: Hunter sandbox output (not re-run by this verifier; the ordering was confirmed from source): DEVELOPER session got 403 only after 12582912 bytes were consumed and spooled to disk; unauthenticated request consumed 0 bytes.

### Blockers

- Capacity, filesystem type and quota of the API container's temporary directory, and whether it is shared with other services, are deployment facts absent from compose.yaml and compose.production.yaml.
- Uvicorn worker count, upstream connection limits and any ingress body-size or timeout policy in front of /api/* are not source-visible; the Caddyfile sets none.
- The 16 MiB sandbox file-size ceiling prevented demonstrating real temp-space exhaustion.

### Resolution plan

- **local:** In a disposable stack, log in as a DEVELOPER member and POST a few MiB, then a larger CSV, to the stream route while watching the API container's temp usage; expect 403 only after the upload completes. Re-run after moving require_organisation_admin ahead of request.stream() and confirm the 403 arrives with no spooled bytes.
- **deployment:** An owner should check the API container's temp-directory size and quota, uvicorn worker and connection limits, and any ingress request-body limit for /api/admin/v1/environments/*/statement-imports/stream, and decide whether concurrent lower-role uploads can exhaust shared temp space.

## Unauthenticated login admits unbounded concurrent 64 MiB Argon2 work on the shared API process

Fingerprint: `api-session-login-unbounded-preauth-argon2-work`.

POST /api/session/login needs no authentication. After body validation it passes only a process-local FixedWindowRateLimiter (10 requests per client address per 60 s, in-memory, soft 10,000-key cap) and then runs one Argon2id verification (time 3, memory 65,536 KiB, parallelism 2) for every admitted request, including unknown e-mails (dummy hash), inside a pooled database session shared with the merchant API. Nothing bounds concurrent verifications, total logins across addresses or per-account attempts. In the sandbox I measured +64 MiB per concurrent verification (1: +64 MiB; 3: +192 MiB, 1.51 s versus 0.35 s on one CPU), and the hunter's 6-way run grew wall time to 27.7 s. The development compose file gives the API container 1 CPU and 512 MiB and the production overlay does not override it. One address can therefore admit 10 simultaneous logins, about 640 MiB of hash memory on top of a roughly 115 MiB resident baseline, and the request thread pool and database pool (default 5 plus 10 overflow) do not obviously cap that below 10. That points to an OOM-kill or multi-second stall of the one API process that also serves merchant payment commands. The effect was not observed because the container limit, ingress limits and IPv6 reachability are deployment facts and no cgroup-limited run was possible. The same root cause covers many-address budgets. Running the burst against a real deployment is not part of validation.

Claimed root cause: The login handler spends memory-hard hashing and a pooled database connection before authentication, and its only admission control is a per-address fixed-window counter; there is no cap on concurrent hash work, no global login budget, no address-prefix aggregation and no per-account throttle.

### Trace

1. **entrypoint** `apps/api/main.py:349` (login): Unauthenticated POST /api/session/login; body needs only a well-formed e-mail and a password of valid length.
2. **propagation** `apps/api/main.py:351` (login): FixedWindowRateLimiter.check keyed by request.client.host (10 per 60 s per address); a different address string is a fresh budget.
3. **propagation** `packages/relaypay/identity/rate_limit.py:33` (FixedWindowRateLimiter.check): Process-local per-key deque; the 10,000-key cap only prunes expired keys and never rejects admission.
4. **propagation** `apps/api/main.py:352` (login): A pooled session and transaction (shared with merchant routes) is opened and held through issue_session.
5. **sink** `packages/relaypay/identity/security.py:117` (issue_session): verify_password runs Argon2id (64 MiB each) for the real hash, or the dummy hash at line 111 for an unknown e-mail, on every admitted request.

Evidence:

- `packages/relaypay/identity/security.py:29`: PasswordHasher(time_cost=3, memory_cost=65_536, parallelism=2): 64 MiB per verification.
- `agents/p3-v01/artifacts/evidence/argon-concurrency.txt:2`: Independent sandbox run: resident memory grows 64 MiB for one verification and 192 MiB for three concurrent ones; wall time 0.35 s then 1.51 s on one CPU.
- `compose.yaml:47`: x-service-defaults limits every service, including the API, to 1 CPU and 512M; compose.production.yaml does not override it.
- `docs/limitations.md:98`: Login rate limits are documented as per API process; no concurrency or global login bound is documented.

### Blockers

- The effective memory and CPU limit and resident baseline of the deployed API container are not source-visible (compose sets 512M and 1 CPU) and no OOM-kill or stall was observed under that cgroup.
- Whether the production ingress accepts IPv6 clients or applies connection, rate or concurrency limits before the login route is not established, which sets how many distinct address budgets one actor can use.
- Actual concurrency reaching the hash is bounded by the server thread pool and database pool in the deployed configuration, which was not observed.

### Resolution plan

- **local:** In an isolated container with the compose limits (512 MiB, 1 CPU) and a dummy database, start the API with production settings, send exactly 10 simultaneous well-formed invalid-credential logins from one address, and record peak container memory, whether the process is OOM-killed, and /health/live latency during the burst. Stop after the first observation.
- **deployment:** The owner should confirm the API container memory and CPU limits and baseline, whether Caddy listens on IPv6 and what per-address or concurrency limits apply to /backend/api/session/login, and review container restart and OOM telemetry. Do not generate login bursts against a live deployment.

## Edge per-minute budget is charged to the unauthenticated API-key prefix before the secret is checked

Fingerprint: `apps/edge/src/index.ts:preauth-key-prefix-rate-budget-exhaustion`.

In the optional edge Worker, any request under /api/v1/ whose Bearer value matches the key-shape regex (rpk_<test|live_like>_<8 base32>.<20-128 URL-safe chars>) is admitted against a Durable Object named by the text before the first dot. The secret is never verified at the edge. The coordinator increments that prefix's 60-per-minute counter (EDGE_RATE_LIMIT in wrangler.jsonc) and returns 429 EDGE_RATE_LIMITED once the counter reaches the limit. Origin authentication happens later and a 401 does not refund the counter. The replay key and timestamp that admit() requires are caller-supplied headers, so distinct replay keys are trivial to generate. Two consequences follow if the Worker fronts the API. (a) A party who knows a merchant's key prefix but not its secret can spend that merchant's per-minute edge allowance with garbage secrets and make genuine edge-routed calls return 429. (b) Cycling prefixes gives an anonymous caller unlimited fresh budgets, so the edge window gives no protection against anonymous volume. The origin GCRA limiter counts only authenticated requests (docs/limitations.md:103), so this is an edge-only accounting difference. Both the per-key-prefix edge window (docs/limitations.md:105, docs/operations/cloudflare-edge.md:8) and the Worker's optional, non-deployed status are documented. Source refutation attempts did not break the trace. No route in the snapshot returns public_prefix after key creation, so a non-holder learns it only from the key holder's own handling of the key (logs, tickets, shared config). That weakens exploitability for half (a) but does not remove it. The Worker is not deployed from this repository, and no Node or Durable Object runtime is available in the sandbox. The counter behaviour is therefore judged from source only.

Claimed root cause: Edge admission accounting runs before credential verification and names its quota owner (the Durable Object) by an attacker-chosen, non-secret identifier, the API-key prefix, so unauthenticated traffic consumes the allowance of the principal that prefix identifies.

### Trace

1. **entrypoint** `apps/edge/src/index.ts:155` (default fetch handler): Any request whose path starts with /api/v1/ is routed to synchronous() without authentication.
2. **propagation** `apps/edge/src/index.ts:96` (synchronous): The Bearer value is only shape-tested against API_KEY (line 95); the tenant becomes key.split('.')[0], and admit() is called at line 97 before the body is read or any credential is checked.
3. **propagation** `apps/edge/src/index.ts:86` (admit): The Durable Object named by the tenant string is called with the caller-supplied replay key and timestamp and the configured limit.
4. **sink** `apps/edge/src/index.ts:74` (TenantCoordinator.fetch): When rate:<minute> has reached the limit the coordinator returns 429 EDGE_RATE_LIMITED. Each admitted call increments the counter at lines 75-77 whether or not the origin later rejects the key.

Evidence:

- `apps/edge/src/index.ts:23`: The API_KEY regex checks shape only; any 8-character base32 prefix and any 20-128 character secret pass.
- `packages/relaypay/identity/security.py:291`: The origin authenticates by exact public_prefix lookup plus digest compare, after the Worker has already charged the counter.
- `apps/edge/wrangler.jsonc:9`: EDGE_RATE_LIMIT is 60 per minute in the checked-in local proof configuration.
- `docs/limitations.md:103`: States the origin limiter counts only requests that authenticated; line 105 states the optional edge Worker adds its own per-key-prefix per-minute window.
- `docs/operations/cloudflare-edge.md:3`: The Worker is optional, a local/CI proof, and not deployed by this repository.

### Blockers

- Whether the Worker is deployed in front of /api/v1, and whether the origin is reachable only through it, are deployment facts not visible in source.
- Whether a non-holder can learn a victim's key prefix is a deployment and operating-practice fact; no route in the snapshot returns public_prefix after key creation.
- Any Cloudflare rate-limiting or WAF rule that bounds anonymous request volume per source, and the deployed EDGE_RATE_LIMIT value, are outside the repository.
- No Node or Durable Object emulator is available in the sandbox (the sandbox runs Python only), so the coordinator counter cannot be exercised locally.

### Resolution plan

- **local:** In an environment with a Workers/Durable Object emulator and dummy identities: create the TenantCoordinator named for one dummy prefix, send EDGE_RATE_LIMIT admit calls with distinct replay keys and a wrong secret, then send one more for the same prefix with a different dummy secret and confirm 429 EDGE_RATE_LIMITED from the coordinator without the origin being contacted; confirm a different prefix is admitted. Do not exceed limit plus one request.
- **deployment:** Owner confirms whether the Worker fronts /api/v1, the effective EDGE_RATE_LIMIT, any per-source Cloudflare rate rule, and where key prefixes appear outside the owning organisation (logs, dashboards, support tooling). Do not send test traffic to live tenants.

## Edge acknowledges webhooks with 202 but drops them after three fixed 2-second retries, with no dead-letter queue or re-drive

Fingerprint: `apps/edge/src/index.ts:queue-exhausted-retries-drop-accepted-webhook`.

The Worker answers 202 to a connector webhook once the body is archived in R2 and a reference is queued. This happens before the origin authenticates or stores the event, and the sender therefore has no reason to resend. The queue consumer maps origin timeouts, 5xx, 408, 425 and 429 and any fetch exception to a retry, and calls message.retry({delaySeconds: 2}). The checked-in consumer config sets max_retries 3 and names no dead_letter_queue. Cloudflare Queues discards a message once its retries are exhausted unless a dead-letter queue is configured, so a correctly signed event that meets roughly six to eight seconds of origin unavailability or rate limiting is lost to the pipeline. The archived bytes stay in R2, but nothing in the repository re-drives them. The origin deduplicates by connector and event ID, so a re-drive would be safe. Permanent 4xx responses are now acknowledged and counted rather than retried (index.ts:135-139, 163), so the earlier retry-permanent-4xx lead is closed. The repository documents the remaining behaviour as accepted (docs/limitations.md:140-142; NEEDS-VALIDATION.md row 5). The delivery guarantee is a deployment property: wrangler.jsonc is a local proof configuration for a Worker that is not deployed from this repository, so the effective retry count, delay, dead-letter queue, retention and any operator re-drive process are unknown. Whether the sender retries after a 202 is also unknown. Severity is limited by the fact that the loss needs an origin outage longer than the retry window, so this is a reliability and resilience concern rather than a directly attacker-controlled flaw. Source refutation attempts did not break the trace. No Queues emulator is available in the sandbox, which runs Python only.

Claimed root cause: Edge acknowledgement is decoupled from origin acceptance, but the consumer's retry budget is a fixed 2 s x 3 with no backoff, dead-letter queue or archive re-drive, so terminal queue behaviour silently discards accepted events.

### Trace

1. **entrypoint** `apps/edge/src/index.ts:110` (webhook): A POST matching the connector events path is shape-checked, admitted, archived by SHA-256 digest, queued (line 124) and answered 202 (line 129) before any origin interaction.
2. **propagation** `apps/edge/src/index.ts:141` (forward): The consumer re-reads the archive, verifies the digest, signs the origin request and maps the origin status through forwardOutcome (lines 135-139): 2xx delivered, other 4xx rejected, everything else including a fetch exception or a missing archive object retry.
3. **sink** `apps/edge/src/index.ts:161` (queue): A retry outcome calls message.retry({delaySeconds: 2}); with max_retries 3 and no dead_letter_queue in wrangler.jsonc line 16, the platform discards the message after the retries are exhausted.

Evidence:

- `apps/edge/wrangler.jsonc:16`: The consumer is configured with max_batch_size 10, max_batch_timeout 1 and max_retries 3; the queues block names no dead_letter_queue.
- `apps/edge/src/index.ts:129`: The sender receives 202 as soon as the reference is queued.
- `docs/limitations.md:140`: States the Worker has no dead-letter queue and that a queued webhook the origin keeps failing is dropped after three delivery retries (continues at line 141).
- `packages/relaypay/connectors/service.py:359`: The origin deduplicates by connector and provider event ID and returns the stored row for identical bytes, so a re-drive of archived bytes would be idempotent.

### Blockers

- The effective queue consumer settings (retry count and delay, dead-letter queue, message retention) of any real deployment are not in the repository; wrangler.jsonc is a local proof configuration and the Worker is not deployed from this repository.
- Whether connector senders retry after a 202, and whether an operator process re-drives archived R2 objects, is not source-visible.
- No Node or Queues emulator is available in the sandbox (Python only), so the discard behaviour cannot be exercised locally.

### Resolution plan

- **local:** In an environment with the Node toolchain and a Queues/R2 emulator and dummy data: run the consumer against a dummy origin that returns 503 for about ten seconds, queue one synthetic reference, and observe that the message is discarded after the third retry while its R2 object remains. Then repeat with a dead_letter_queue configured to confirm the message lands there.
- **deployment:** Owner inspects the deployed consumer's max_retries, retry delay, dead_letter_queue and retention, and any scheduled job that re-drives sha256/ archive objects. Compare the count of 202 webhook responses with origin inbound_webhook_events rows over a past origin outage. Generate no traffic.

## Unauthenticated webhook admission creates a new coordinator, queue message and archive object per caller-chosen event ID, with no aggregate bound or cleanup

Fingerprint: `apps/edge/src/index.ts:webhook-event-id-do-cardinality`.

If the Worker fronts the connector webhook route, any caller can POST to /api/inbound/v1/connectors/con_<32 hex>/events with a shape-valid connector ID (existence is not checked), a unique x-provider-event-id, a fabricated v1=<64 hex> signature, up to 1 MiB of body, and the two caller-chosen edge admission headers x-relaypay-edge-replay-key (16-128 URL-safe characters) and x-relaypay-edge-timestamp (within the replay window), without which admit() rejects the request with 400 EDGE_REPLAY_KEY_REQUIRED or 401 EDGE_REPLAY_WINDOW_EXCEEDED. The edge never verifies the provider signature or the connector. The per-minute budget is a counter in a Durable Object named `${connectorId}:${eventId}`, so each new event ID yields a fresh 60-per-minute budget and a newly created coordinator that persists a rate:<minute> key. Neither the coordinator nor wrangler.jsonc prunes anything, and the repository documents that the Worker never prunes its replay and rate state (docs/limitations.md:140). Each request also writes a content-addressed R2 object sha256/<digest>. The object is only reused when the body bytes are identical, so retained R2 growth needs distinct bodies, but the object is never deleted. It then enqueues a reference, and the consumer later makes an origin request that is rejected 401 (acked as rejected). Per-request size is capped at 1 MiB by readBoundedBody and the origin has its own provider HMAC, timestamp window and event/bytes dedupe, so no forged event is accepted. The impact is limited to cost and capacity: Durable Object, R2 and Queue usage on the operator's account, plus origin work shared with legitimate webhooks. The edge has no per-connector, per-source or aggregate bound in source. The route's public reachability, Cloudflare WAF or rate rules, account quotas and any R2 lifecycle rule are deployment facts outside the repository. The Worker is not deployed from this repository (docs/operations/cloudflare-edge.md:3). The prior lead is recorded as a deployment item (NEEDS-VALIDATION.md row 8). Source refutation attempts did not break the trace, and no Node or Workers emulator is available in the sandbox.

Claimed root cause: Edge admission state (coordinator selection, archive key, queue reference) is keyed on values the caller chooses before any provider authentication, and neither the Worker nor its configuration imposes an aggregate cap, pruning or lifecycle on that state.

### Trace

1. **entrypoint** `apps/edge/src/index.ts:154` (default fetch handler): A POST matching /api/inbound/v1/connectors/con_<32 hex>/events is routed to webhook() with no authentication.
2. **propagation** `apps/edge/src/index.ts:113` (webhook): Only the event ID, provider timestamp and v1= signature header shapes are regex-checked; the body is buffered up to 1 MiB (line 114) and admit() is called with `${connectorId}:${eventId}` at line 116. admit() at line 116 additionally requires caller-supplied x-relaypay-edge-replay-key (line 85) and x-relaypay-edge-timestamp (checked in the coordinator at line 69); neither is secret.
3. **propagation** `apps/edge/src/index.ts:86` (admit): getByName(tenant) creates or reuses a Durable Object whose 60-per-minute budget is private to that name, so every new event ID gets a fresh budget.
4. **sink** `apps/edge/src/index.ts:122` (webhook): The body is written to R2 under sha256/<digest> (retained) and a reference is queued at line 124; nothing deletes either.

Evidence:

- `apps/edge/src/index.ts:77`: The coordinator persists a minute-bucket counter for every new name and has no alarm or deletion.
- `apps/edge/src/index.ts:111`: The only connector and event checks at the edge are regular-expression shape tests (lines 111-113).
- `apps/edge/wrangler.jsonc:13`: The archive bucket is declared with no lifecycle rule in the repository; the queue consumer forwards every reference (line 16).
- `packages/relaypay/connectors/service.py:338`: The provider HMAC is first verified at the origin, so unauthenticated bodies are archived and forwarded before rejection.
- `docs/limitations.md:140`: States the Worker has no dead-letter queue and never prunes its replay and rate state.

### Blockers

- Whether the Worker route is attached to a publicly reachable hostname with the coordinator, R2 bucket and queue bindings is not source-visible; the Worker is not deployed from this repository.
- Cloudflare WAF or rate-limiting rules, account quotas, R2 lifecycle rules and Durable Object storage limits that would bound aggregate growth are outside the repository.
- Meaningful shared impact (cost, origin capacity during a spike) cannot be measured without the deployed topology, and load tests are prohibited.
- No Node or Workers emulator is available in the sandbox (Python only).

### Resolution plan

- **local:** With a Workers emulator and dummy data, send ten requests, each with a distinct event ID, a distinct small body, a fresh x-relaypay-edge-replay-key and a current x-relaypay-edge-timestamp, under one dummy connector ID, and confirm ten coordinators, ten R2 objects and ten queue messages are created with no per-connector cap and that each origin forward is rejected 401. Do not exceed that count.
- **deployment:** Owner inspects the deployed route attachment, any zone rate-limit or WAF rule on /api/inbound/v1/connectors/*, the R2 bucket lifecycle policy, and Durable Object and R2 usage metrics for objects that match no inbound_webhook_events row. Do not probe the endpoint.

## Grafana keeps the built-in admin account on its default password while only the login form is disabled

Fingerprint: `compose.yaml/grafana-builtin-admin-default-credentials-with-anonymous-viewer`.

The observability profile runs grafana/grafana:13.1.0 with anonymous Viewer on and GF_AUTH_DISABLE_LOGIN_FORM=true, and sets no GF_SECURITY_ADMIN_PASSWORD and no GF_AUTH_BASIC_ENABLED override. Hiding the login form does not by itself disable HTTP basic auth for the built-in admin user, whose password is the vendor default unless overridden, so a principal who can reach the port may authenticate as Admin over the API and add datasources aimed at internal hosts (the provisioned Prometheus datasource is editable:false, but new ones can be created). The behaviour of the pinned image is not source-visible and cannot be run here (no Grafana image or network in the sandbox), so this is unverified. Reachability is also a deployment fact: compose.yaml publishes 3001 on all interfaces for the optional profile, and compose.production.yaml rebinds to 127.0.0.1:3001. The dashboards read only aggregate relaypay_* series, so the anonymous Viewer exposure itself is low sensitivity; the claimed escalation is the default admin credential.

Claimed root cause: Anonymous-Viewer hardening is done by hiding the login form only; the admin credential is left at the image default and basic auth is not disabled.

### Trace

1. **entrypoint** `compose.yaml:392` (grafana ports): 3001:3000 is published on all interfaces in the base compose file (observability profile).
2. **propagation** `compose.yaml:385` (grafana environment): Anonymous Viewer is on and the login form is disabled; no admin password or basic-auth override is set.
3. **propagation** `compose.production.yaml:97` (grafana ports override): Production rebinds to 127.0.0.1:3001, reducing reachability but not changing credentials.
4. **sink** `infra/observability/grafana/provisioning/datasources/prometheus.yaml:8` (datasource url): The provisioned datasource proxies to http://prometheus:9090 from the Grafana container; an Admin could add datasources for other hosts on the compose network.

Evidence:

- `compose.yaml:385`: GF_AUTH_ANONYMOUS_ENABLED, GF_AUTH_ANONYMOUS_ORG_ROLE=Viewer and GF_AUTH_DISABLE_LOGIN_FORM=true are the only Grafana auth settings.
- `docs/security/audits/2026-11-03/NEEDS-VALIDATION.md:265`: Prior lead on observability host ports covered exposure and port binding, not Grafana credentials.
- `infra/observability/grafana/provisioning/datasources/prometheus.yaml:10`: Datasource is provisioned editable:false.

### Blockers

- Whether grafana/grafana:13.1.0 accepts basic auth for the built-in admin account at its default password with the login form disabled is not source-visible; it must be observed on a throwaway local instance.
- Whether any lower-trust principal can reach port 3001 (host users, tunnels, reverse proxies, base compose on a reachable host) is a deployment fact.

### Resolution plan

- **local:** On an owner-controlled disposable Grafana 13.1.0 container started with the same GF_* variables and no network exposure, request /api/user with basic auth for the built-in admin account and the vendor default password and check whether an Admin identity is returned; then confirm that GF_SECURITY_ADMIN_PASSWORD plus GF_AUTH_BASIC_ENABLED=false removes the path.
- **deployment:** Owner confirms whether the observability profile runs in any shared environment, which interfaces expose 3001, and that the admin password was rotated or basic auth disabled there.

## Signed connector webhook bytes are admitted again by every other ACTIVE connector

Fingerprint: `connectors/inbound-signature-not-bound-to-connector`.

The inbound HMAC covers only '<timestamp>.' plus the body, keyed with the one global COMMERCE_CONTROL_SECRET. The connector id (path) and event id (header) are outside it. The 2026-12-13 replay fix (migration 0037) returns the stored event for identical signed bytes, but its lookup is filtered by connector.id. The same signed timestamp and body posted to a second ACTIVE connector, including one owned by another organisation, therefore inserts a new PENDING event owned by that connector's organisation. The worker hands only the bytes and provider event id to mock_commerce.synchronize_event, which selects the payment link by relaypay_payment_id alone and sets PAID or REFUNDED with no applied-event or ordering record, so a replayed capture applied after a refund would set the link back to PAID. Source confirms the admission gap, and I could not run the commerce effect (no commerce database in the sandbox). The attack needs a valid signed message that the actor does not hold the secret to mint. Nothing in source lets a tenant or any other lower-trust principal obtain one: signatures are not stored or returned by any API, and a tenant can only create connectors. The shared-secret holder can already apply any event directly through the commerce control endpoint (apps/commerce/main.py POST /v1/events/{id}). The candidate is therefore only an escalation for a party that can observe or re-send in-window signed traffic (proxy, log, queue or archive reader). Whether such a party exists is a deployment fact. Expected severity if the fact holds is low: bounded to a 300 s window, commerce state only, no ledger or money movement.

Claimed root cause: Authenticity (global HMAC over timestamp and body) and replay deduplication (per connector) are scoped differently, and the commerce handler has no event-level idempotency or ordering, so the 0037 same-signed-message control does not hold across connectors.

### Trace

1. **entrypoint** `apps/api/routes/inbound.py:15` (post_event): Unauthenticated POST; connector id from the path, event id, timestamp and signature from headers, body read, the global secret passed in.
2. **propagation** `packages/relaypay/connectors/service.py:337` (accept_inbound_webhook): HMAC over timestamp and body only; connector id and event id are not in the MAC.
3. **propagation** `packages/relaypay/connectors/service.py:352` (accept_inbound_webhook): Connector chosen by path id and status ACTIVE only; connectors are ACTIVE from creation (service.py:93).
4. **propagation** `packages/relaypay/connectors/service.py:377` (accept_inbound_webhook): Signed-bytes dedupe is filtered by connector.id, so a different connector finds no match and a new PENDING event row is inserted (line 386-396).
5. **propagation** `apps/worker/poller.py:131` (_process_inbound_webhooks): Claimed event passes only payload and provider event id to synchronize_event, not the connector or organisation.
6. **sink** `packages/relaypay/mock_commerce/service.py:98` (synchronize_event): Payment link selected by relaypay_payment_id alone; link set to PAID (line 112) or REFUNDED (line 125) with no ordering or applied-event guard.

Evidence:

- `packages/relaypay/connectors/service.py:373`: Comment and predicate show the dedupe is deliberately per connector and only keyed on timestamp and body digest.
- `docs/api/reference.md:169`: Documents the shared secret and the unsigned event id; says nothing about cross-connector admission.
- `apps/commerce/main.py:106`: POST /v1/events/{event_id} already lets a holder of the same shared secret apply any event, so the secret holder gains nothing from the replay.
- `packages/relaypay/mock_commerce/service.py:112`: payment.captured.v1 sets PAID regardless of a prior REFUNDED state.

### Blockers

- Who can observe or re-send a valid signed connector request inside the 300 s window (ingress or proxy capture, logs, Worker R2 archive and queue readers) is not visible in source; the actor holds no secret, so without such a position the candidate has no attacker.
- The commerce database effect (capture replayed after refund) was not run because the sandbox has no commerce database.
- Whether the real commerce producer binds events to one connector or enforces ordering is outside the repository.

### Resolution plan

- **local:** In a throwaway fixture with a dummy commerce database and two dummy connectors in different organisations, admit a signed capture to connector A, a signed refund to A, and process both; then post the identical capture bytes with the same timestamp to connector B within 300 s, run the poller handler, and record the link and order status. Then bind the connector id into the MAC, or dedupe on (timestamp, digest) globally, and confirm B returns a replay (200, Inbound-Replayed). Stop after the observation.
- **deployment:** The owner should state who can read or re-send commerce-to-RelayPay requests inside 300 s (reverse proxy and access logs, Cloudflare R2 archive and Queue permissions, any shared network segment) and whether the commerce sender targets more than one connector id.

## Provider signed NOT_FOUND carries no freshness binding and could be replayed as proof of absence

Fingerprint: `mock_provider/signed-not-found-no-freshness-replay`.

The provider simulator answers GET /v1/effects/{stable_key} for an unknown key with a 404 body {accountId, outcome:NOT_FOUND, stableKey} signed by HMAC-SHA256 over the body bytes only. The body has no timestamp, nonce or per-request value. RelayPay's _classify_not_found accepts any byte-identical copy whose signature verifies and whose (accountId, stableKey) matches as VERIFIED_NOT_FOUND. Once PROVIDER_NOT_FOUND_GRACE_SECONDS have passed since last_sent_at, record_lookup_observation records VERIFIED_NOT_FOUND_FINAL and the operation finalizes FAILED (ADR-011). A copy captured before the effect existed would therefore still be accepted later if it could be injected into the RelayPay-to-provider response, and RelayPay would fail an operation the provider actually executed. Stable keys have the form authorize:/capture:/void:<payment public id>, so a merchant can obtain a signed 404 for its own keys from the unauthenticated lookup. No source-visible path lets a merchant or any other principal place such a copy in RelayPay's lookup response. Exploitation needs an on-path or intermediary position on the RelayPay-to-provider hop (plain HTTP http://provider:8001 in compose.production.yaml). Whether any principal holds that position is a deployment fact. The provider is a synthetic simulator, and ADR-011 says a real PSP adapter must set its own grace window. I confirmed from source that the body is unbound and that the validator performs no freshness check. The injection precondition is not observable from the snapshot. Reconciliation (MISSING_INTERNAL_TRANSACTION) is documented as the detective control.

Claimed root cause: mock_provider.service.signature signs only the response body, so a signed absence answer stays valid indefinitely. provider_operations.validation._classify_not_found checks only the signature and the (accountId, stableKey) pair, and ADR-011 makes the first verified not-found after the grace period terminal.

### Trace

1. **entrypoint** `apps/provider/main.py:182` (lookup): Unauthenticated GET /v1/effects/{stable_key}?account_id= returns a signed 404 NOT_FOUND for an unknown key of a known account.
2. **propagation** `packages/relaypay/mock_provider/service.py:388` (lookup_effect): _reply signs not_found_body(account, key) with PROVIDER_SIGNING_SECRET; the body and signature contain no timestamp, nonce or effect state.
3. **propagation** `packages/relaypay/provider_operations/validation.py:104` (_classify_not_found): Accepts a 404 whose HMAC verifies and whose identity pair matches and returns VERIFIED_NOT_FOUND with no freshness check.
4. **sink** `packages/relaypay/provider_operations/service.py:363` (record_lookup_observation): After PROVIDER_NOT_FOUND_GRACE_SECONDS since last_sent_at the attempt becomes VERIFIED_NOT_FOUND_FINAL and the operation finalizes FAILED.

Evidence:

- `packages/relaypay/mock_provider/service.py:73`: signature() is HMAC-SHA256 over the body bytes only.
- `packages/relaypay/provider_operations/validation.py:89`: _signature_valid recomputes the same body-only HMAC and compares it with compare_digest.
- `docs/adr/011-signed-not-found-is-proof-of-absence.md:1`: Accepted design: a verified not-found after the grace period is terminal proof of absence; the stated consequence names provider-side loss and reconciliation detection, not replay.
- `compose.production.yaml:9`: PROVIDER_BASE_URL is http://provider:8001, plain HTTP with no TLS or mTLS configured in source.

### Blockers

- Source does not show any principal who can sit on or inject into the RelayPay-to-provider HTTP response path. The merchant and webhook entrypoints have no route that supplies a lookup response, so the realistic attacker is a compromised container or proxy on the internal network.
- It is not established whether any real PSP adapter would reuse this body-only signature scheme; only the synthetic simulator signs NOT_FOUND here.
- ADR-011 does not say whether the owner accepts or compensates for replayed absence answers beyond reconciliation.

### Resolution plan

- **local:** In the throwaway DB with a fake transport, create a sent operation whose provider effect is SUCCEEDED, set last_sent_at older than the grace period, feed record_lookup_observation a stored signed NOT_FOUND captured earlier, and show the operation goes FAILED. This shows the validator behaviour only, not the injection position. Do not contact any live provider.
- **deployment:** Owner should confirm which containers and proxies can reach or sit between api/worker and provider:8001 and whether the hop crosses any untrusted element. If a real PSP adapter is planned, confirm its absence answers carry a timestamp or request-bound value or run over authenticated TLS.

## Unauthenticated traffic can push other tenants' raw request-log rows out of the single global retention window

Fingerprint: `packages/relaypay/observability/record-request-shared-retention-ring-unauth-eviction`.

Every non-excluded request, including unauthenticated and unmatched ones, writes a request_logs row, and a 1% coin flip then deletes every row beyond the newest REQUEST_LOG_RETENTION (default 10000, minimum 100) across all tenants. Enough anonymous requests therefore remove other tenants' rows from the raw 'usage' and 'operational-metrics' lists. Reproduced locally with retention 100 and the prune probability forced to 1.0: a dummy tenant's 6 rows dropped to 0 after 105 anonymous writes, while its usage_rollups total (6) survived. The tenant-visible loss is limited to the raw recent-request list, since the durable hourly rollups are kept, and docs/configuration.md describes the cap as approximate and global, so impact is low and the open question is attacker cost.

Claimed root cause: Retention and pruning use one global window ordered by created_at with no per-tenant or per-scope quota and no separation of anonymous from authenticated traffic; the per-request write happens before any authentication or rate limit.

### Trace

1. **entrypoint** `apps/api/main.py:229` (security_headers middleware): Any request outside health, metrics and the preview path is persisted, authenticated or not.
2. **propagation** `apps/api/main.py:237` (record_request call): run_in_threadpool is awaited before the response is returned, on the shared SQLAlchemy pool.
3. **propagation** `packages/relaypay/observability/service.py:87` (prune branch): With probability 0.01 deletes every request_logs row beyond OFFSET retention, ordered by created_at across all tenants.
4. **sink** `packages/relaypay/operations/service.py:105` (usage and operational-metrics resources): Tenant reads of request_logs return only the rows that survived the global window.

Evidence:

- `packages/relaypay/config.py:90`: REQUEST_LOG_RETENTION default 10000 (ge=100), one window for the whole table.
- `packages/relaypay/observability/service.py:42`: Anonymous requests are recorded under scope anonymous:none and share the same ring.
- `docs/configuration.md:92`: The cap is documented as approximate and enforced by probabilistic pruning.
- `agents/p3-v06/artifacts/evidence/request-log-collision-and-window.txt:1`: Independent sandbox run, CHECK2: tenant rows 6 -> 0 after 105 anonymous writes with retention 100; rollup total 6 survives.

### Blockers

- Edge Worker, WAF or Caddy admission limits for unauthenticated traffic are not source-visible, so the attacker cost of roughly REQUEST_LOG_RETENTION requests is unknown.
- The deployed REQUEST_LOG_RETENTION value and the real request_logs turnover rate are not source-visible.
- Whether tenants depend on the raw usage and operational-metrics lists as retained history, rather than a recent-activity view backed by the durable rollups, is a product decision not visible in source.

### Resolution plan

- **local:** Already reproduced at the record_request level in the sandbox with retention 100 and a forced prune. A full-stack check would run the app against an isolated database with REQUEST_LOG_RETENTION=100, create two dummy tenants' rows, send about 150 unauthenticated requests over HTTP and list the tenants' usage resource, then stop; no load generation.
- **deployment:** An owner should check ingress and edge configuration for per-IP or global admission limits on unauthenticated /api paths, the configured REQUEST_LOG_RETENTION, and the observed request_logs turnover rate with read-only queries.

## Tenant-created connectors grow API gauge series and per-scrape work without bound once /metrics is enabled

Fingerprint: `packages/relaypay/observability/refresh-operational-gauges-unbounded-connector-series`.

An organisation administrator can create connectors without any count limit (one per new reference). When OBSERVABILITY_ENABLED is true, each /metrics scrape selects every connector row across all tenants and sets three gauge series per connector public id on the process-wide registry; series are never removed. Heap and the exposition body grow linearly with the total connector count. Independent sandbox check: about 2.26 KB of gauge heap and about 0.31 KB of exposition per connector at 500, 2000 and 4000 connectors, and a repeat pass over the same ids added no further series. At the 512M container limit in compose.yaml roughly 200k connectors would be needed by extrapolation, which was not run. The scrape endpoint is off by default and not on the public ingress path, and docs/limitations.md already documents the unauthenticated scrape and its connector query, so this is a bounded-hardening candidate whose decisive facts are deployment facts.

Claimed root cause: refresh_operational_gauges selects all connector rows with no limit and uses the tenant-created connector public id as a gauge label value, so tenant-driven cardinality accumulates in a shared process-wide registry; connector creation has no per-organisation cap.

### Trace

1. **entrypoint** `apps/api/routes/admin.py:1125` (post_connector_version): An authenticated ORGANISATION_ADMIN session creates a connector version; a new reference creates a new Connector row.
2. **propagation** `packages/relaypay/connectors/service.py:60` (create_connector_version): Only require_organisation_admin gates creation; no per-organisation or per-environment connector count limit.
3. **propagation** `packages/relaypay/observability/service.py:150` (refresh_operational_gauges): SELECT Connector.public_id, circuit_state with no WHERE or LIMIT across all tenants, then three labelled gauge sets per row.
4. **sink** `packages/relaypay/observability/metrics.py:142` (circuit_state Gauge): Three labelled series per connector id are kept for the life of the process and rendered on every scrape.

Evidence:

- `apps/api/main.py:320`: /metrics returns 404 unless OBSERVABILITY_ENABLED, then refreshes gauges on every scrape.
- `packages/relaypay/config.py:87`: OBSERVABILITY_ENABLED defaults to False.
- `compose.yaml:48`: Service memory limit 512M with restart unless-stopped.
- `docs/limitations.md:115`: The unauthenticated scrape endpoint, connector IDs on one gauge and the connector query are documented; the scrape is off by default and internal in production.
- `agents/p3-v06/artifacts/evidence/connector-gauge-growth.txt:1`: Independent sandbox run: linear growth of about 2.26 KB heap and about 0.31 KB exposition per connector, no further growth on a second pass over the same ids.

### Blockers

- OBSERVABILITY_ENABLED is False by default; its deployed value, who can reach /metrics and the scrape cadence are not source-visible.
- The deployed API memory limit, restart policy, any per-tenant connector quota and any admin-route rate limit outside the repository are not source-visible.
- The tens-to-hundreds of thousands of connectors needed to exhaust memory were not created locally (stress is prohibited).

### Resolution plan

- **local:** Insert a few thousand dummy connectors for a dummy organisation in the throwaway database, call refresh_operational_gauges once and record query time, series count and render size, then stop at the growth curve; gauge growth alone is already measured.
- **deployment:** An owner should confirm whether OBSERVABILITY_ENABLED is true in any shared deployment, the API container memory limit, any per-organisation connector quota, and the current connector row count per organisation with a read-only COUNT query.

## Payout dispatch re-polls AMBIGUOUS attempts first with no lease or backoff, so enough non-terminal attempts can starve every tenant's new payouts

Fingerprint: `packages/relaypay/payouts/service.py:run_payout_batch-ambiguous-attempts-head-of-line`. Related change: 22f9cc6 stamps updated_at on an unchanged ambiguous lookup; the lead's verdict is unchanged.

run_payout_batch selects PREPARED and AMBIGUOUS attempts across all organisations ordered by updated_at ascending with LIMIT 25 (the poller passes no organisation filter). Re-dispatching an AMBIGUOUS attempt is lookup-only (last_sent_at is set), and a repeated ambiguous classification re-assigns the same attempt status, review_reason and payout status, so no UPDATE is emitted and onupdate updated_at does not advance; evidence and history rows are inserts only. The verifier confirmed each step in source; SENT attempts, by contrast, are lease-stamped in claim_stale_sent_attempts. The oldest 25 persistently ambiguous attempts therefore occupy every batch ahead of newer PREPARED payouts of other tenants. A local reproduction on the throwaway database could not be run by the verifier (the database host did not resolve in two sandbox attempts), so the hunter's recorded run (25 AMBIGUOUS attempts of one dummy tenant, another tenant's PREPARED payout not dispatched in three batches) is source-consistent but not independently reproduced. The decisive missing fact is a lower-trust trigger: a signed PENDING answer persists indefinitely, but the simulator produces PENDING only through a control-secret fault directive, tenant-controlled beneficiary references are length-aligned between API (128) and bank (128), and other ambiguous classes (transport, mismatch, not-found) either resolve at the not-found grace or follow an infrastructure fault. Without a tenant-reachable way to hold 25 attempts non-terminal this is ordinary pending-payout load and a fairness defect rather than an attacker-induced shared-availability effect.

Claimed root cause: The non-terminal retry set (AMBIGUOUS) is selected by a global ORDER BY updated_at with a fixed LIMIT, and repeating an unchanged ambiguous classification never changes the row, so the oldest unresolved attempts keep the batch slots while PREPARED work waits behind them.

### Trace

1. **entrypoint** `apps/worker/poller.py:100` (_dispatch_payouts (scheduled every 1.0 s)): The single poller calls run_payout_batch for all organisations with the default limit 25 and no organisation filter.
2. **propagation** `packages/relaypay/payouts/service.py:1060` (run_payout_batch): Selects attempts with status PREPARED or AMBIGUOUS ordered by (updated_at, id) limit 25; AMBIGUOUS attempts get no lease, backoff or updated_at bump.
3. **propagation** `packages/relaypay/payouts/service.py:593` (prepare_attempt_send): An attempt with last_sent_at set returns a lookup-only PreparedAttempt without modifying the row.
4. **propagation** `packages/relaypay/payouts/service.py:785` (record_bank_observation): An ambiguous result assigns the same AMBIGUOUS attempt status, review_reason and REQUIRES_REVIEW payout status, so no column changes.
5. **sink** `packages/relaypay/model_mixins.py:20` (UpdatedAtMixin.updated_at): updated_at changes only on an emitted UPDATE, so the same oldest ambiguous attempts sort first on every tick and displace newer PREPARED attempts.

Evidence:

- `packages/relaypay/payouts/service.py:1004`: claim_stale_sent_attempts leases SENT attempts through updated_at and SKIP LOCKED; there is no equivalent for AMBIGUOUS attempts.
- `packages/relaypay/payouts/models.py:159`: uq_payout_attempts_active limits one active attempt per payout; the count of ambiguous attempts is bounded only by a tenant's payouts and balance.
- `packages/relaypay/mock_bank/service.py:128`: The simulator produces PENDING only through a fault directive set with the bank control secret.
- `agents/p3-v07/artifacts/evidence/c4-payout-ambiguous-head-of-line.txt:1`: Verifier attempt: sandbox database host did not resolve (two attempts); this check is unavailable and is not counted as evidence of the effect.

### Blockers

- Source does not show whether a lower-trust organisation administrator can make the real or simulated bank answer non-terminally (pending, signature or response mismatch, transport failure) for at least 25 of their own payouts; the simulator only does so through a control-secret fault directive.
- The verifier could not re-run the local database reproduction (database host unresolvable in the sandbox); the starvation shape rests on source reading plus the hunter's recorded run.
- Whether documented bank semantics let a tenant-initiated payout stay pending long enough is an owner/bank-integration fact.

### Resolution plan

- **local:** In the approved sandbox with the throwaway database available, create N ambiguous attempts for dummy tenant A (signed PENDING fake bank), one PREPARED payout for dummy tenant B, call run_payout_batch(limit=N) several times and confirm B stays PREPARED; then confirm a lease/next-attempt bump or PREPARED-first ordering lets B dispatch in the first batch.
- **deployment:** Owner checks the bank integration documentation or sandbox for whether a tenant-initiated payout can stay pending for long periods, and inspects payout_attempts in AMBIGUOUS older than a few minutes with their organisation distribution. Do not generate load against a deployed bank or poller.

## A timezone-naive WHOIS createdAt aborts risk scoring and leaves the review PENDING with no escalation

Fingerprint: `relaypay/risk_review/checks:naive-whois-created-at-aborts-review`.

check_domain subtracts a parsed createdAt from an aware 'now' but catches only ValueError. A valid ISO date or datetime without an offset ('2014-03-02', '2014-03-02T00:00:00') raises TypeError, the scoring transaction rolls back, and because prepare_review already committed a PENDING review shell, the next request with the same snapshot is treated as a replay and returns the PENDING review without retrying. No hard-stop finding, escalation or event is written for that snapshot even when it is a PROHIBITED_CATEGORY site. Phase 3 verifier reproduced this end to end locally with an injected snapshot source: first call raised TypeError, stored review PENDING with 0 versions/findings/escalations, and the replay returned PENDING unchanged; an offset-aware value, 'garbage' and a missing value did not fail. The blocker is provenance: the only in-repo snapshot source emits 'Z'-suffixed fixtures behind a closed site_ref Literal, so a lower-trust party influencing whois.createdAt is not established. Shares the PENDING-shell replay half of its root cause with the broader candidate risk-review-execute-aborts-leaving-pending-shell-on-snapshot-content; this candidate is the naive-timestamp trigger only.

Claimed root cause: Incomplete exception handling around datetime arithmetic (checks.py:160-162, only ValueError caught for a naive/aware subtraction) combined with replay logic that never re-executes a committed PENDING review (service.py:127-137, 223).

### Trace

1. **entrypoint** `apps/api/routes/admin.py:2359` (post_risk_review): Operator POST fetches the snapshot from the configured service, prepares a PENDING review and executes it.
2. **propagation** `packages/relaypay/risk_review/service.py:246` (execute_review): deterministic_checks runs inside the write transaction, after the PENDING shell was committed by prepare_review.
3. **propagation** `packages/relaypay/risk_review/checks.py:160` (check_domain): datetime.fromisoformat accepts naive strings; line 161 subtracts the result from an aware now and raises TypeError, which the except ValueError at line 162 does not catch.
4. **sink** `packages/relaypay/risk_review/service.py:223` (execute_review): A later call finds the committed PENDING shell, sets replayed=True and returns it unchanged, so no hard stop or escalation is ever produced.

Evidence:

- `packages/relaypay/risk_review/checks.py:162`: except ValueError does not catch the TypeError from aware-minus-naive subtraction.
- `packages/relaypay/risk_review/snapshot.py:18`: SiteSnapshot validates snapshot as an arbitrary dict[str, object]; no field-level validation of whois.createdAt.
- `apps/merchant_site/main.py:28`: Fixtures all use 'Z'-suffixed createdAt and site_ref is a closed Literal, so no in-repo source emits a naive value.
- `agents/p3-v05/artifacts/evidence/stuck-pending.txt:1`: Phase 3 reproduction: naive createdAt '2014-03-02' and '2014-03-02T00:00:00' raise TypeError on a PROHIBITED_CATEGORY snapshot and the replay returns PENDING with 0 versions, findings and escalations; '...+05:30' and 'garbage' escalate normally.

### Blockers

- Lower-trust control of whois.createdAt is not established: the only in-repo snapshot source returns six code-defined fixtures with Z-suffixed timestamps, so reachability depends on the contract and provenance of the deployed RISK_SITE_BASE_URL service (not source-visible).
- No source path retries or retires a PENDING review, so permanence and operator recovery depend on deployment procedures (not source-visible).

### Resolution plan

- **local:** In a throwaway database with a dummy organisation and environment, inject a snapshot source whose PROHIBITED_CATEGORY snapshot (the apps/merchant_site fixture) has whois.createdAt set to '2014-03-02', then separately to '2014-03-02T00:00:00'. For each value call prepare_review and execute_review (deterministic findings provider, now=datetime.now(UTC)) and confirm TypeError and a stored review in PENDING with zero versions, findings and escalations; repeat both calls for the same snapshot and confirm the replay returns PENDING unchanged. Controls: '2014-03-02T00:00:00Z' must end ESCALATED. Then confirm a fix (treat naive timestamps as UTC or catch TypeError, and re-execute reviews that are still PENDING) yields ESCALATED for the naive values. The Phase 3 harness agents/p3-v05/scratch/stuck.py shows one working shape of this check.
- **deployment:** Owner inspects the configured snapshot service contract for timestamp formats and who can influence WHOIS-derived fields, and whether PENDING reviews are alerted on or recoverable by an operator.

## An unmapped decline code from the recovery payment network aborts the shared recovery batch

Fingerprint: `relaypay/subscriptions/execution:unmapped-decline-code-aborts-recovery-batch`. Related change: 22f9cc6 isolates any per-action exception in the recovery batch; the lead's verdict is unchanged.

execute_payment_action classifies a FAILED observation with classify_provider_code, which raises ValueError for any code outside seven mapped values. The error escapes after the action was committed as EXECUTING, replays raise again, and run_recovery_action_batch catches only RelayPayError. Re-verified locally with an injected network returning CARD_BLOCKED: every tick aborted with ValueError, the head action stayed EXECUTING and another tenant's later-due retry stayed SCHEDULED. The decisive fact, whether the real recovery network can return such a code or omit the code field, is not source-visible: the shipped simulator returns only mapped codes and tenants have no input to the network's answer.

Claimed root cause: classify_provider_code is strict and its ValueError is neither handled in execute_payment_action nor caught in the batch loop, and _http_observation substitutes 'UNKNOWN' for a missing code, which is also unmapped. The batch has no per-action failure isolation.

### Trace

1. **entrypoint** `apps/worker/poller.py:111` (_run_subscription_recovery): Periodic worker task runs the global recovery batch across tenants against the configured RECOVERY_NETWORK_BASE_URL.
2. **propagation** `packages/relaypay/subscriptions/execution.py:392` (run_recovery_action_batch): Selects the single oldest due action across tenants (SCHEDULED, AMBIGUOUS or EXECUTING) and calls execute_payment_action.
3. **propagation** `packages/relaypay/subscriptions/execution.py:332` (execute_payment_action): classify_provider_code(observation.code) raises ValueError for an unmapped counterparty code after _prepare_action already committed EXECUTING.
4. **sink** `packages/relaypay/subscriptions/execution.py:429` (run_recovery_action_batch): Only RelayPayError is caught, so the ValueError aborts the tick and the same head action is selected on the next tick.

Evidence:

- `packages/relaypay/subscriptions/policy.py:58`: classify_provider_code raises ValueError for any code outside the seven-entry map.
- `packages/relaypay/subscriptions/network.py:101`: The HTTP observation takes the code from the counterparty response or the unmapped string 'UNKNOWN' when absent.
- `apps/worker/poller.py:184`: Task exceptions are logged and the task reruns on its schedule; there is no quarantine or backoff.
- `agents/p3-v04/artifacts/evidence/check-unmapped.txt:1`: Independent local run: three consecutive ticks aborted with ValueError, the head retry stayed EXECUTING and the other tenant's retry stayed SCHEDULED.

### Blockers

- Whether the configured recovery payment network can return a failure code outside INSUFFICIENT_FUNDS, TEMPORARY_DECLINE, DO_NOT_HONOUR, LOST_OR_STOLEN, AUTHENTICATION_REQUIRED, EXPIRED_METHOD and TRANSPORT_UNKNOWN, or omit the code field, is a counterparty contract fact. The shipped simulator does not do so.
- Whether the deployed worker is supervised, partitioned per tenant or alerted on repeated batch failure is a deployment fact.

### Resolution plan

- **local:** Already observed locally with an injected network (check-unmapped.txt). After a fix that isolates per-action failures, re-run the same harness and confirm the other tenant's retry executes on the first tick.
- **deployment:** Owner reviews the real recovery payment network's documented decline codes and whether the code field can be absent, and checks the worker's restart, alerting and partitioning, without sending live requests.

## Risk review aborts after committing a PENDING shell when snapshot text defeats quote validation or date parsing, and retries replay the empty shell

Fingerprint: `risk-review-execute-aborts-leaving-pending-shell-on-snapshot-content`.

prepare_review commits a PENDING RiskReview before the model pass. execute_review then raises an unhandled ValueError when a model quote is not a substring of the JSON-escaped, PII-tokenized snapshot text (for example a flagged claim containing a double quote or newline, which json.dumps escapes while the keyword quote cutter does not), and check_domain raises TypeError for a timezone-naive whois.createdAt. Nothing from the deterministic checks, hard stop or escalation is persisted and the route returns an error. Every later request for the same snapshot digest takes the replayed branch and returns the empty PENDING review, and nothing in source retries or retires a PENDING review. Phase 3 verifier reproduced both failure shapes locally with an injected snapshot source: the unmodified PROHIBITED_CATEGORY fixture escalates (15 findings, 1 escalation), while a flagged claim with a double quote or newline, or a naive createdAt, leaves status PENDING with 0 versions, 0 findings and 0 escalations on both the failing call and the replay. An aware offset createdAt, garbage createdAt and an email inside a flagged string did NOT fail, so the hunter's mention of tokenized emails/phones is not reproduced. Exploitability depends on whether the deployed snapshot service reflects merchant-controlled strings; in this repository the only source is the merchant-site service with six code-defined fixtures and a closed site_ref Literal. Overlaps with the naive-createdAt candidate (relaypay/risk_review/checks:naive-whois-created-at-aborts-review), which shares the PENDING-shell replay half of this root cause.

Claimed root cause: Review identity is the snapshot digest and the PENDING shell is committed before fallible steps; the replay branch treats any existing review as complete; quote validation compares raw-string quotes against json.dumps-escaped text without catching ValueError, and check_domain catches only ValueError around aware-minus-naive subtraction.

### Trace

1. **entrypoint** `apps/api/routes/admin.py:2359` (post_risk_review): Operator with workflows:write requests a review for one of six closed siteRef values; the snapshot content comes from the configured RISK_SITE_BASE_URL service.
2. **propagation** `packages/relaypay/risk_review/service.py:127` (prepare_review): The PENDING RiskReview shell is committed in its own transaction before provider and validation run; an existing review for the digest returns replayed=True.
3. **propagation** `packages/relaypay/risk_review/service.py:241` (execute_review): validate_model_findings raises ValueError outside any handler and before the write transaction.
4. **propagation** `packages/relaypay/risk_review/checks.py:161` (check_domain): Aware now minus a naive parsed createdAt raises TypeError; only ValueError is caught at line 162.
5. **sink** `packages/relaypay/risk_review/service.py:223` (execute_review): Replay returns the PENDING shell via read_review_payload, so no findings, version, hard stop or escalation is ever written for that digest.

Evidence:

- `packages/relaypay/risk_review/findings.py:77`: Quote substring test is against redacted_snapshot_text, which is the json.dumps-escaped text (findings.py:56-64).
- `packages/relaypay/risk_review/findings.py:124`: deterministic_findings cuts quotes from decoded strings, so characters JSON escapes (quote, newline) never match.
- `apps/merchant_site/main.py:28`: The only in-repo snapshot source returns six code-defined fixtures, none of which trigger the failure; site_ref is a closed Literal.
- `agents/p3-v05/artifacts/evidence/stuck-pending.txt:1`: Phase 3 reproduction: control escalates; quote-char, newline and naive createdAt variants raise and the retry returns PENDING with zero versions/findings/escalations; aware-offset, garbage and email variants do not fail.

### Blockers

- In this repository site_ref is a closed Literal and the merchant-site service returns only code-defined fixtures, so no lower-trust text reaches the snapshot; whether a deployed snapshot service reflects merchant-controlled strings (claims, policies, catalogue titles, WHOIS createdAt) is not source-visible.
- No operator workflow exists in source to retire or re-run a PENDING review, and no worker consumes PENDING reviews; whether deployment procedures or alerts cover stuck reviews is not source-visible.
- The HTTP route and a real (non-fake) findings provider were not exercised; the quote-mismatch trigger depends on how the deployed provider cuts quotes.

### Resolution plan

- **local:** In a throwaway database with a dummy organisation and environment, inject a snapshot source returning the PROHIBITED_CATEGORY fixture (apps/merchant_site) with one string field edited per case: (a) a flagged keyword such as 'replica' within 40 characters of a double-quote character, (b) the same with a newline character, (c) whois.createdAt '2014-03-02'. For each case call prepare_review then execute_review (deterministic findings provider, now=datetime.now(UTC)) and confirm ValueError (a, b) or TypeError (c) and a stored review in PENDING with zero versions, findings and escalations; repeat both calls for the same snapshot and confirm the replay returns PENDING unchanged. The unmodified fixture is the control and must end ESCALATED. Then confirm a fix (catch and persist the deterministic results, normalise naive timestamps to UTC, compare quotes against the unescaped text, or re-execute reviews still PENDING) turns the three cases into ESCALATED. The Phase 3 harness agents/p3-v05/scratch/stuck.py shows one working shape of this check.
- **deployment:** Owner confirms what service feeds RISK_SITE_BASE_URL in each environment, whether merchant-controlled strings and WHOIS timestamps are forwarded unchanged, which timestamp formats it can emit, how an operator recovers a stuck PENDING review, and whether PENDING reviews older than a few minutes are alerted on.

## Provider, bank, commerce, recovery-network and merchant-site simulators read request bodies with no cap before authentication

Fingerprint: `simulators/no-request-body-cap-provider-bank-commerce-recovery-site`.

install_request_body_limit is called only from apps/api/main.py:134, apps/receiver/main.py:32 and apps/dispute_network/main.py:18. The provider, bank, commerce, communication_network and merchant_site apps are plain FastAPI, and their control and effect handlers authenticate (or accept unauthenticated effects) inside the handler after FastAPI has read and parsed the whole body. The verifier confirmed in the sandbox that the recovery-network app has no middleware and parses a 3 MiB message body (422) where a capped reference app returns 413; the hunter's recorded run showed a 24 MiB body fully read by commerce before a 401. docs/limitations.md already states that these services have no cap in this checkout. A shared-availability effect was not demonstrated (memory exhaustion was not exercised, by rule). Reachability is a deployment fact: compose.yaml publishes 8001-8007 on all interfaces, while compose.production.yaml resets the simulator ports and keeps them off the ingress network. This is hardening of test doubles unless a lower-trust principal can reach the ports.

Claimed root cause: The ASGI body-limit middleware was never installed on the provider, bank, commerce, communication_network and merchant_site apps, and their authentication runs after body parsing.

### Trace

1. **entrypoint** `apps/commerce/main.py:106` (post_event): POST /v1/events/{event_id} declares payload: dict[str, object]; FastAPI reads and parses the whole body before authenticate() runs.
2. **propagation** `apps/provider/main.py:164` (mutate): POST /v1/effects on the shared provider is unauthenticated and parsed into EffectRequest after the whole body is buffered.
3. **propagation** `packages/relaypay/body_limit.py:122` (install_request_body_limit): The cap exists but is installed only on the API, receiver and dispute network.
4. **sink** `compose.yaml:173` (provider service): uvicorn runs the provider with no body limit in a 512M, 1 CPU container published on 8001 in the base file.

Evidence:

- `agents/p3-v07/artifacts/evidence/c2-simulator-body-cap.txt:1`: Verifier sandbox run: recovery-network app has no user middleware and answers a 3 MiB body with 422 after parsing; a capped reference app answers 413.
- `docs/limitations.md:111`: Documents that provider, bank, commerce, recovery-network and merchant-site have no body cap in this checkout.
- `compose.production.yaml:52`: Production overlay resets simulator ports and attaches only api, receiver and console to ingress.
- `compose.yaml:177`: Base compose publishes 8001 (and 8003-8007) on all interfaces with dev default secrets.

### Blockers

- The effective deployment (which compose files are used, host firewall, network attachment) is not source-visible, so reachability of the simulator ports by a lower-trust principal is unknown.
- Memory behaviour and recovery on a very large body (OOM kill, restart impact on the payment path) was not and may not be exercised; only the absence of a cap and full read of multi-MiB bodies were shown.

### Resolution plan

- **local:** In the sandbox, install the cap on a copy of each simulator create_app with a 3 MiB body and assert 413; keep bodies small and do not push toward memory exhaustion.
- **deployment:** Owner checks the rendered compose configuration for each deployed environment (docker compose -f compose.yaml -f compose.production.yaml config) to confirm provider, bank, commerce, recovery-network and merchant-site publish no ports and share no network with untrusted workloads, and that base compose.yaml is never used on a reachable host.
