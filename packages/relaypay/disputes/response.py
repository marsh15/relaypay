"""What the dispute network receives: the merchant's reply with the evidence behind it.

The bytes depend only on the draft, the case and the payment's finished operations, so freezing the
same draft again gives the same package until another operation, such as a refund, finishes.
"""

import html
from collections.abc import Iterable

from sqlalchemy import select
from sqlalchemy.orm import Session

from relaypay.disputes.evidence import field_words
from relaypay.disputes.models import DisputeCase, DisputeDraftVersion
from relaypay.disputes.package import PackageFile
from relaypay.errors import not_found
from relaypay.evidence.service import payment_evidence
from relaypay.idempotency import canonical_json_bytes
from relaypay.money import format_rupees
from relaypay.payments.models import PaymentIntent
from relaypay.provider_operations.models import (
    OperationHistory,
    ProviderAttempt,
    ProviderOperation,
)


def payment_record(session: Session, case: DisputeCase) -> dict[str, object]:
    """The disputed payment as the provider signed it and the ledger booked it."""
    payment = session.get_one(PaymentIntent, case.payment_intent_id)
    evidence = payment_evidence(
        session, organisation_id=case.organisation_id, payment_public_id=payment.public_id
    )
    if evidence is None:
        raise not_found("Payment intent")
    # Only the answer that finished an operation proves its result. A later one can say otherwise.
    signed = {
        operation_id: digest
        for operation_id, digest in session.execute(
            select(ProviderOperation.public_id, ProviderAttempt.response_sha256)
            .join(OperationHistory, OperationHistory.provider_operation_id == ProviderOperation.id)
            .join(ProviderAttempt, ProviderAttempt.id == OperationHistory.evidence_attempt_id)
            .where(
                ProviderOperation.payment_intent_id == payment.id,
                OperationHistory.to_status.in_(("SUCCEEDED", "FAILED")),
            )
        )
    }
    amounts = {item["operationId"]: item["amount"] for item in evidence["resources"]}
    return {
        "payment": {
            key: evidence["paymentIntent"][key]
            for key in ("id", "merchantReference", "amount", "currency", "createdAt")
        },
        "operations": [
            {
                "id": item["id"],
                "kind": item["kind"],
                "status": item["status"],
                "amount": amounts[item["id"]],
                "finalizedAt": item["finalizedAt"],
                "signedAnswerSha256": signed[item["id"]].hex(),
            }
            for item in evidence["providerOperations"]
            if item["finalizedAt"] is not None
        ],
        "journals": evidence["ledger"]["journals"],
        "postings": evidence["ledger"]["postings"],
    }


def render_response(
    case: DisputeCase, draft: DisputeDraftVersion, record: dict[str, object]
) -> tuple[bytes, PackageFile]:
    """``response.html`` for a person and ``payment-evidence.json`` for a machine."""
    payment, operations = record["payment"], record["operations"]
    assert isinstance(payment, dict) and isinstance(operations, list)
    evidence = [(field_words(field), case.source_snapshot[field]) for field in _cited(case, draft)]
    body = [
        f"<h1>Response to dispute {_text(case.network_dispute_id)}</h1>",
        f"<p>{_text(draft.response_text)}</p>",
        _table(
            "Dispute",
            [
                ("Reason", _words(case.reason_code)),
                ("Disputed amount", format_rupees(case.amount)),
                ("Answer due", case.due_at.isoformat()),
            ],
        ),
        _table(
            "Payment",
            [
                ("Payment", payment["id"]),
                ("Merchant reference", payment["merchantReference"]),
                ("Amount ordered", format_rupees(payment["amount"])),
                ("Ordered at", payment["createdAt"]),
            ],
        ),
        _table(
            "What the payment provider confirmed",
            [
                (
                    f"{_words(item['kind'])} {item['status'].lower()}",
                    f"{format_rupees(item['amount'])} at {item['finalizedAt']}, "
                    f"signed answer SHA-256 {item['signedAnswerSha256']}",
                )
                for item in operations
            ],
        ),
        _table("Evidence", evidence),
    ]
    page = (
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        f"<title>Dispute {_text(case.network_dispute_id)}</title></head>"
        f"<body>{''.join(body)}</body></html>"
    )
    return page.encode(), PackageFile(
        name="payment-evidence.json",
        media_type="application/json",
        content=canonical_json_bytes(record),
    )


def _cited(case: DisputeCase, draft: DisputeDraftVersion) -> list[str]:
    """The snapshot fields that the draft cites, without the payment, which has its own table."""
    cited: dict[str, None] = {}
    for citation in draft.selected_evidence:
        paths = citation["fieldPaths"]
        assert isinstance(paths, list)
        cited |= dict.fromkeys(case.source_snapshot if "$" in paths else paths)
    return [field for field in cited if field != "paymentId"]


def _text(value: object) -> str:
    return html.escape(str(value))


def _words(code: str) -> str:
    return code.replace("_", " ").capitalize()


def _table(title: str, rows: Iterable[tuple[str, object]]) -> str:
    cells = "".join(
        f'<tr><th scope="row">{_text(name)}</th><td>{_text(value)}</td></tr>'
        for name, value in rows
    )
    return f"<h2>{_text(title)}</h2><table>{cells}</table>" if cells else ""
