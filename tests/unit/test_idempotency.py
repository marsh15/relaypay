from relaypay.contracts import RefundCreate
from relaypay.idempotency import build_fingerprint, canonical_json_bytes, digest_secret


def test_canonical_json_has_stable_sorted_representation() -> None:
    assert canonical_json_bytes({"b": 2, "a": {"z": 1, "x": 0}}) == (b'{"a":{"x":0,"z":1},"b":2}')


def test_fingerprint_binds_route_path_and_validated_body() -> None:
    def fingerprint(command: str = "capture", payment: str = "1", amount: int = 500) -> bytes:
        return build_fingerprint(
            api_version="v1",
            method="POST",
            route_template=f"/payment_intents/{{payment_intent_id}}/{command}",
            path_params={"payment_intent_id": "pay_" + payment * 32},
            body=RefundCreate(amount=amount, currency="INR"),
        ).sha256

    # One input changes at a time, so that no other difference can hide a missing one.
    assert fingerprint() == fingerprint()
    assert fingerprint(command="authorize") != fingerprint()
    assert fingerprint(payment="2") != fingerprint()
    assert fingerprint(amount=501) != fingerprint()


def test_secret_digest_is_peppered_and_stable() -> None:
    assert digest_secret("key", "pepper-a") == digest_secret("key", "pepper-a")
    assert digest_secret("key", "pepper-a") != digest_secret("key", "pepper-b")
