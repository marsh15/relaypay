# RelayPay Python SDK

The public `relaypay_sdk` package (`packages/relaypay_sdk`) is a hand-written facade over a private
client generated from [`contracts/openapi/v2.0.0.json`](../../contracts/openapi/v2.0.0.json). The
generator is pinned (`openapi-python-client==0.29.1`, configured in `openapi-python-client.yml`)
and `make sdk-drift` fails if the generated code no longer matches the contract. The contract's
`info.version` is `2.0.0`; only the generator's `package_version_override: 0.9.0` is out of date.

```python
from relaypay_sdk import RelayPayClient

with RelayPayClient(
    base_url="http://localhost:8000",
    api_key="rpk_test_example.secret",
) as client:
    for payment in client.iter_payment_intents(page_size=25):
        print(payment.id)
```

The API listens on port 8000 in the development stack, which is also the `PUBLIC_BASE_URL` default.

## What the facade covers

| Export | Purpose |
| --- | --- |
| `RelayPayClient` | The whole merchant journey: `create_customer`, `find_customer` (by your reference), `create_payment_intent` (always `INR`), `authorize`, `capture`, `void`, `refund`, `get_payment_intent_v2`, `get_operation`, `list_payment_intents` (one page), and `iter_payment_intents` and `iter_refunds`, which follow cursors. The caller supplies every idempotency key |
| `APIKey` | Validates the `rpk_test_` or `rpk_live_like_` prefix and exposes `.environment` |
| `IdempotencyKey` | Bounded value (1 to 255 characters); `IdempotencyKey.new()` generates `rpi_` plus a random token |
| `PaymentIntent`, `PaymentIntentPage` | Typed results |
| `RelayPayAPIError` | Raised when RelayPay answers with an error; carries `status_code`, `code`, `message`, `details`, `request_id` (from `X-Request-ID`), and `retry_after`. A body that does not match the error envelope yields code `UNEXPECTED_RESPONSE` |
| `RelayPayConnectionError` | Raised when no response arrives (a refused connection, a timeout, a connection that breaks). The request [may have taken effect](#when-no-response-arrives) |
| `RelayPayError` | The base of both, for code that treats them alike |
| `retry_guidance`, `RetryGuidance` | Treats 429, 502, 503, 504 and a lost response (`status_code=None`) as transient, and only for `GET`/`HEAD`/`OPTIONS` or a mutation that carries an idempotency key. The client itself does not retry |
| `verify_webhook` | `verify_webhook(body=, timestamp=, signature=, secret=)` checks a `v1=` signature over `"<timestamp>." + body` with a constant-time comparison; call it before parsing the JSON |

Applications must not decode or construct pagination cursors.

## Examples

Offline verification of an exact-byte webhook signature:

```bash
uv run python examples/python/verify_webhook.py
```

Sending one signed synthetic event to the local receiver. The script's default secret matches the
development stack's `RECEIVER_WEBHOOK_SECRET`; pass `--secret` if you changed it:

```bash
uv run python examples/python/webhook_simulator.py
```

The event body in both examples is a minimal fixture (`type: payment.captured`), not the shape
RelayPay emits (`payment.captured.v1` with `schemaVersion`, `occurredAt`, and `data`); the
receiver only requires the body `id` to match the header.

Listing payment intents needs the running stack and a TEST key (see the README for how to read the
seeded key). `RELAYPAY_BASE_URL` defaults to `http://localhost:8000`:

```bash
RELAYPAY_TEST_API_KEY=rpk_test_... \
  uv run python examples/python/list_payment_intents.py
```

## A payment from start to refund

```python
customer = client.create_customer(merchant_customer_reference="customer-42")
payment = client.create_payment_intent(
    customer_id=customer["id"],
    merchant_reference="order-1001",
    amount=100_000,
    idempotency_key=IdempotencyKey.new(),
)
client.authorize(payment["id"], idempotency_key=IdempotencyKey.new(), hold_seconds=3600)
client.capture(payment["id"], idempotency_key=IdempotencyKey.new(), amount=60_000)  # partial
refund = client.refund(
    payment["id"],
    amount=10_000,
    merchant_refund_reference="return-7",
    idempotency_key=IdempotencyKey.new(),
)
if refund["status"] == "PROCESSING":  # the provider has not answered yet
    refund = client.get_operation(refund["operationId"])
client.get_payment_intent_v2(payment["id"])  # status, hold, fee split, void
list(client.iter_refunds(payment["id"]))  # with your own references
```

`create_customer` takes no key; if its reference is already in use, `error.details["customerId"]` names the
customer that has it.

## When no response arrives

A request without a response may still have taken effect. Keep each `IdempotencyKey` with the order it
belongs to and repeat the call with the same key: it returns the original result and never charges twice.
The client does not retry by itself, because only the caller knows how long the customer can wait.

```python
def capture(client: RelayPayClient, payment_id: str, key: IdempotencyKey) -> dict[str, Any]:
    for attempt in range(5):
        try:
            return client.capture(payment_id, idempotency_key=key)
        except RelayPayError as error:
            guidance = retry_guidance(
                method="POST",
                status_code=getattr(error, "status_code", None),  # None: no response arrived
                idempotency_key=key.value,
                retry_after=getattr(error, "retry_after", None),
            )
            if not guidance.retryable:
                raise
        time.sleep(max(guidance.minimum_delay_seconds or 0, random.uniform(0, 2**attempt)))
    raise TimeoutError(f"No answer about {payment_id} yet; ask again later with the same key")
```

## The generated client

`relaypay_sdk._generated` covers every route, including the admin API. Merchant routes parse into
typed models: `OperationResult` for a final outcome, `OperationAccepted` while the provider has not
decided, and `ErrorResponse` for a refusal. The package is private, so its names can change with the
contract.
