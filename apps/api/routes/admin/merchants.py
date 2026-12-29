"""Merchant accounts: balances, fees, ledger settlement, beneficiaries and payouts."""

import uuid
from datetime import UTC, datetime
from typing import Annotated, Literal, TypedDict

from fastapi import APIRouter, Depends, Header, Query, Response
from pydantic import AwareDatetime, Field, model_validator
from relaypay.contracts import EmptyCommand, StrictRequest
from relaypay.errors import RelayPayError
from relaypay.fees.service import create_fee_schedule_version
from relaypay.idempotency import build_fingerprint
from relaypay.identity.security import Principal
from relaypay.identity.service import (
    append_audit,
    require_organisation_admin,
)
from relaypay.merchant_balances.models import MerchantAccount
from relaypay.merchant_balances.service import (
    MerchantBalances,
    create_admin_merchant_account,
    list_admin_merchant_accounts,
    list_balance_transactions,
    read_admin_balances,
    read_admin_balances_batch,
    run_settlement,
)
from relaypay.operations.service import journal_subjects
from relaypay.payouts.service import (
    create_beneficiary,
    create_payout,
    create_retry,
    list_beneficiaries,
    list_payouts,
)
from sqlalchemy.orm import Session

from apps.api.routes.admin.common import AdminDeps, IdempotencyKey, resolve_merchant_account


class MerchantAccountCreate(StrictRequest):
    reference: str = Field(min_length=1, max_length=128)
    name: str = Field(min_length=1, max_length=128)


class BeneficiaryCreate(StrictRequest):
    reference: str = Field(min_length=1, max_length=128)
    display_name: str = Field(alias="displayName", min_length=1, max_length=128)
    bank_account_reference: str = Field(alias="bankAccountReference", min_length=1, max_length=128)


class PayoutCreate(StrictRequest):
    merchant_account_id: str = Field(alias="merchantAccountId", min_length=1, max_length=64)
    beneficiary_id: str = Field(alias="beneficiaryId", min_length=1, max_length=64)
    amount: int = Field(strict=True, gt=0)
    currency: Literal["INR"]


MAX_FEE_PAISE = 10_000_000  # INR 1 lakh, far above any per-payment platform fee


class BalanceResponse(TypedDict):
    """Balances for one merchant account in minor currency units."""

    merchantAccountId: str
    currency: str
    pending: int
    available: int
    reserved: int
    receivable: int
    payoutEligible: int


def _balance_response(merchant: MerchantAccount, balances: MerchantBalances) -> BalanceResponse:
    return {
        "merchantAccountId": merchant.public_id,
        "currency": merchant.currency,
        "pending": balances.pending,
        "available": balances.available,
        "reserved": balances.reserved,
        "receivable": balances.receivable,
        "payoutEligible": balances.payout_eligible,
    }


class FeeScheduleCreate(StrictRequest):
    """The platform fee on captures from now on, or from ``effectiveFrom``."""

    mdr_bps: int = Field(alias="mdrBps", ge=0, le=10_000)
    fixed_paise: int = Field(alias="fixedPaise", ge=0, le=MAX_FEE_PAISE, default=0)
    gst_bps: int = Field(alias="gstBps", ge=0, le=10_000, default=1_800)
    min_fee_paise: int | None = Field(alias="minFeePaise", ge=0, le=MAX_FEE_PAISE, default=None)
    max_fee_paise: int | None = Field(alias="maxFeePaise", ge=0, le=MAX_FEE_PAISE, default=None)
    effective_from: AwareDatetime | None = Field(alias="effectiveFrom", strict=False, default=None)

    @model_validator(mode="after")
    def _bounds_are_ordered(self) -> "FeeScheduleCreate":
        if (
            self.min_fee_paise is not None
            and self.max_fee_paise is not None
            and self.min_fee_paise > self.max_fee_paise
        ):
            raise ValueError("minFeePaise must not exceed maxFeePaise")
        return self


def add_routes(router: APIRouter, deps: AdminDeps) -> None:
    PrincipalDep = Annotated[Principal, Depends(deps.principal)]
    WriterDep = Annotated[Principal, Depends(deps.writer)]
    session_factory = deps.session_factory
    settings = deps.settings
    run_once = deps.run_once

    @router.get("/admin/v1/environments/{environment_id}/merchant-accounts")
    def get_merchant_accounts(
        environment_id: str, principal: PrincipalDep
    ) -> list[dict[str, object]]:
        with session_factory() as session, session.begin():
            return [
                {
                    "id": item.public_id,
                    "reference": item.reference,
                    "name": item.name,
                    "currency": item.currency,
                    "isDefault": item.is_default,
                    "status": item.status,
                }
                for item in list_admin_merchant_accounts(
                    session,
                    principal=principal,
                    environment_public_id=environment_id,
                )
            ]

    @router.post("/admin/v1/environments/{environment_id}/merchant-accounts", status_code=201)
    def post_merchant_account(
        environment_id: str,
        payload: MerchantAccountCreate,
        principal: WriterDep,
    ) -> dict[str, object]:
        with session_factory() as session, session.begin():
            item = create_admin_merchant_account(
                session,
                principal=principal,
                environment_public_id=environment_id,
                reference=payload.reference,
                name=payload.name,
            )
            return {
                "id": item.public_id,
                "reference": item.reference,
                "name": item.name,
                "currency": item.currency,
                "isDefault": item.is_default,
                "status": item.status,
            }

    @router.get("/admin/v1/environments/{environment_id}/merchant-account-balances")
    def get_merchant_account_balances_batch(
        environment_id: str,
        principal: PrincipalDep,
        account_ids: Annotated[list[str], Query(alias="accountId", max_length=10)],
    ) -> list[BalanceResponse]:
        """Return up to ten active accounts, omitting unknown or unavailable balances.

        Match results by merchantAccountId. Duplicate IDs return a single balance.
        """
        with session_factory() as session, session.begin():
            return [
                _balance_response(merchant, balances)
                for merchant, balances in read_admin_balances_batch(
                    session,
                    principal=principal,
                    environment_public_id=environment_id,
                    merchant_public_ids=account_ids,
                )
                if balances is not None
            ]

    @router.get(
        "/admin/v1/environments/{environment_id}/merchant-accounts/{merchant_account_id}/balances"
    )
    def get_merchant_account_balances(
        environment_id: str,
        merchant_account_id: str,
        principal: PrincipalDep,
    ) -> dict[str, object]:
        with session_factory() as session, session.begin():
            merchant, balances = read_admin_balances(
                session,
                principal=principal,
                environment_public_id=environment_id,
                merchant_public_id=merchant_account_id,
            )
            return dict(_balance_response(merchant, balances))

    @router.get(
        "/admin/v1/environments/{environment_id}/merchant-accounts/"
        "{merchant_account_id}/balance-transactions"
    )
    def get_merchant_account_balance_transactions(
        environment_id: str,
        merchant_account_id: str,
        principal: PrincipalDep,
    ) -> list[dict[str, object]]:
        with session_factory() as session, session.begin():
            items = list_balance_transactions(
                session,
                principal=principal,
                environment_public_id=environment_id,
                merchant_public_id=merchant_account_id,
            )
            journals = journal_subjects(session, [item.journal_id for item in items])
            return [
                {
                    "id": item.public_id,
                    **journals[item.journal_id],
                    "type": item.transaction_type,
                    "pendingDelta": item.pending_delta,
                    "availableDelta": item.available_delta,
                    "receivableDelta": item.receivable_delta,
                    "payoutClearingDelta": item.payout_clearing_delta,
                    "currency": item.currency,
                    "createdAt": item.created_at.isoformat(),
                }
                for item in items
            ]

    @router.post(
        "/admin/v1/environments/{environment_id}/merchant-accounts/"
        "{merchant_account_id}/fee-schedules",
        status_code=201,
    )
    def post_fee_schedule(
        environment_id: str,
        merchant_account_id: str,
        payload: FeeScheduleCreate,
        principal: WriterDep,
        idempotency_key: IdempotencyKey,
    ) -> Response:
        """Append the account's next fee version. Versions are never edited or removed."""
        require_organisation_admin(principal)

        def append_version(
            session: Session, organisation_id: uuid.UUID, resolved_environment_id: uuid.UUID
        ) -> dict[str, object]:
            now = datetime.now(UTC)
            starts = payload.effective_from or now
            if starts < now:
                raise RelayPayError(
                    code="FEE_SCHEDULE_IN_THE_PAST",
                    message="A fee schedule cannot start before it is created",
                    http_status=422,
                )
            account = resolve_merchant_account(
                session, organisation_id, resolved_environment_id, merchant_account_id
            )
            version = create_fee_schedule_version(
                session,
                merchant_account_id=account.id,
                effective_from=starts,
                mdr_bps=payload.mdr_bps,
                fixed_paise=payload.fixed_paise,
                gst_bps=payload.gst_bps,
                min_fee_paise=payload.min_fee_paise,
                max_fee_paise=payload.max_fee_paise,
            )
            append_audit(
                session,
                principal=principal,
                environment_id=resolved_environment_id,
                action="FEE_SCHEDULE_CREATED",
                target_type="FEE_SCHEDULE",
                target_id=version.public_id,
                details={"merchantAccountId": account.public_id, "version": version.version},
            )
            return {
                "id": version.public_id,
                "merchantAccountId": account.public_id,
                "version": version.version,
                "effectiveFrom": version.effective_from.isoformat(),
                "mdrBps": version.mdr_bps,
                "fixedPaise": version.fixed_paise,
                "gstBps": version.gst_bps,
                "minFeePaise": version.min_fee_paise,
                "maxFeePaise": version.max_fee_paise,
                "refundFeePolicy": version.refund_fee_policy,
            }

        return run_once(
            principal,
            environment_id,
            idempotency_key,
            "/merchant-accounts/{merchant_account_id}/fee-schedules",
            {"merchant_account_id": merchant_account_id},
            payload,
            append_version,
        )

    @router.post(
        "/admin/v1/environments/{environment_id}/merchant-accounts/"
        "{merchant_account_id}/settlements"
    )
    def post_merchant_account_settlement(
        environment_id: str,
        merchant_account_id: str,
        payload: EmptyCommand,
        principal: WriterDep,
        idempotency_key: Annotated[str, Header(alias="Idempotency-Key", min_length=1)],
    ) -> Response:
        fingerprint = build_fingerprint(
            api_version="admin-v1",
            method="POST",
            route_template=(
                "/environments/{environment_id}/merchant-accounts/{merchant_account_id}/settlements"
            ),
            path_params={
                "environment_id": environment_id,
                "merchant_account_id": merchant_account_id,
            },
            body=payload,
        )
        result = run_settlement(
            session_factory,
            principal=principal,
            environment_public_id=environment_id,
            merchant_public_id=merchant_account_id,
            idempotency_key=idempotency_key,
            fingerprint=fingerprint,
            key_pepper=settings.IDEMPOTENCY_KEY_PEPPER.get_secret_value(),
        )
        headers = {"Content-Type": "application/json"}
        if result.replayed:
            headers["Idempotency-Replayed"] = "true"
        return Response(content=result.body, status_code=result.status_code, headers=headers)

    @router.get("/admin/v1/environments/{environment_id}/beneficiaries")
    def get_beneficiaries(environment_id: str, principal: PrincipalDep) -> list[dict[str, object]]:
        with session_factory() as session, session.begin():
            return [
                {
                    "id": item.public_id,
                    "reference": item.reference,
                    "displayName": item.display_name,
                    "bankAccountReference": item.bank_account_reference,
                    "currency": item.currency,
                    "status": item.status,
                }
                for item in list_beneficiaries(
                    session,
                    principal=principal,
                    environment_public_id=environment_id,
                )
            ]

    @router.post("/admin/v1/environments/{environment_id}/beneficiaries", status_code=201)
    def post_beneficiary(
        environment_id: str,
        payload: BeneficiaryCreate,
        principal: WriterDep,
    ) -> dict[str, object]:
        with session_factory() as session, session.begin():
            item = create_beneficiary(
                session,
                principal=principal,
                environment_public_id=environment_id,
                reference=payload.reference,
                display_name=payload.display_name,
                bank_account_reference=payload.bank_account_reference,
            )
            return {
                "id": item.public_id,
                "reference": item.reference,
                "displayName": item.display_name,
                "bankAccountReference": item.bank_account_reference,
                "currency": item.currency,
                "status": item.status,
            }

    @router.get("/admin/v1/environments/{environment_id}/payouts")
    def get_payouts(environment_id: str, principal: PrincipalDep) -> list[dict[str, object]]:
        with session_factory() as session, session.begin():
            return [
                {
                    "id": item.public_id,
                    "amount": item.amount,
                    "currency": item.currency,
                    "status": item.status,
                    "failureCode": item.failure_code,
                    "reviewReason": item.review_reason,
                }
                for item in list_payouts(
                    session,
                    principal=principal,
                    environment_public_id=environment_id,
                )
            ]

    @router.post("/admin/v1/environments/{environment_id}/payouts")
    def post_payout(
        environment_id: str,
        payload: PayoutCreate,
        principal: WriterDep,
        idempotency_key: Annotated[str, Header(alias="Idempotency-Key", min_length=1)],
    ) -> Response:
        fingerprint = build_fingerprint(
            api_version="admin-v1",
            method="POST",
            route_template="/environments/{environment_id}/payouts",
            path_params={"environment_id": environment_id},
            body=payload,
        )
        result = create_payout(
            session_factory,
            principal=principal,
            environment_public_id=environment_id,
            merchant_public_id=payload.merchant_account_id,
            beneficiary_public_id=payload.beneficiary_id,
            amount=payload.amount,
            idempotency_key=idempotency_key,
            fingerprint=fingerprint,
            key_pepper=settings.IDEMPOTENCY_KEY_PEPPER.get_secret_value(),
        )
        headers = {"Content-Type": "application/json"}
        if result.replayed:
            headers["Idempotency-Replayed"] = "true"
        return Response(content=result.body, status_code=result.status_code, headers=headers)

    @router.post("/admin/v1/environments/{environment_id}/payouts/{payout_id}/attempts")
    def post_payout_retry(
        environment_id: str,
        payout_id: str,
        payload: EmptyCommand,
        principal: WriterDep,
        idempotency_key: Annotated[str, Header(alias="Idempotency-Key", min_length=1)],
    ) -> Response:
        fingerprint = build_fingerprint(
            api_version="admin-v1",
            method="POST",
            route_template="/environments/{environment_id}/payouts/{payout_id}/attempts",
            path_params={"environment_id": environment_id, "payout_id": payout_id},
            body=payload,
        )
        result = create_retry(
            session_factory,
            principal=principal,
            environment_public_id=environment_id,
            payout_public_id=payout_id,
            idempotency_key=idempotency_key,
            fingerprint=fingerprint,
            key_pepper=settings.IDEMPOTENCY_KEY_PEPPER.get_secret_value(),
        )
        headers = {"Content-Type": "application/json"}
        if result.replayed:
            headers["Idempotency-Replayed"] = "true"
        return Response(content=result.body, status_code=result.status_code, headers=headers)
