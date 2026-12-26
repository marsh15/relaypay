from __future__ import annotations

from collections.abc import Mapping
from typing import Any, TypeVar, BinaryIO, TextIO, TYPE_CHECKING, Generator

from attrs import define as _attrs_define
from attrs import field as _attrs_field

from ..types import UNSET, Unset

from ..models.refund_view_status import RefundViewStatus
from typing import cast
from typing import Literal, cast






T = TypeVar("T", bound="RefundView")



@_attrs_define
class RefundView:
    """ 
        Attributes:
            amount (int):
            created_at (str):
            currency (Literal['INR']):
            failure_code (None | str):
            id (str):
            merchant_refund_reference (None | str):
            operation_id (str):
            payment_intent_id (str):
            refunded_at (None | str):
            status (RefundViewStatus):
     """

    amount: int
    created_at: str
    currency: Literal['INR']
    failure_code: None | str
    id: str
    merchant_refund_reference: None | str
    operation_id: str
    payment_intent_id: str
    refunded_at: None | str
    status: RefundViewStatus
    additional_properties: dict[str, Any] = _attrs_field(init=False, factory=dict)





    def to_dict(self) -> dict[str, Any]:
        amount = self.amount

        created_at = self.created_at

        currency = self.currency

        failure_code: None | str
        failure_code = self.failure_code

        id = self.id

        merchant_refund_reference: None | str
        merchant_refund_reference = self.merchant_refund_reference

        operation_id = self.operation_id

        payment_intent_id = self.payment_intent_id

        refunded_at: None | str
        refunded_at = self.refunded_at

        status = self.status.value


        field_dict: dict[str, Any] = {}
        field_dict.update(self.additional_properties)
        field_dict.update({
            "amount": amount,
            "createdAt": created_at,
            "currency": currency,
            "failureCode": failure_code,
            "id": id,
            "merchantRefundReference": merchant_refund_reference,
            "operationId": operation_id,
            "paymentIntentId": payment_intent_id,
            "refundedAt": refunded_at,
            "status": status,
        })

        return field_dict



    @classmethod
    def from_dict(cls: type[T], src_dict: Mapping[str, Any]) -> T:
        d = dict(src_dict)
        amount = d.pop("amount")

        created_at = d.pop("createdAt")

        currency = cast(Literal['INR'] , d.pop("currency"))
        if currency != 'INR':
            raise ValueError(f"currency must match const 'INR', got '{currency}'")

        def _parse_failure_code(data: object) -> None | str:
            if data is None:
                return data
            return cast(None | str, data)

        failure_code = _parse_failure_code(d.pop("failureCode"))


        id = d.pop("id")

        def _parse_merchant_refund_reference(data: object) -> None | str:
            if data is None:
                return data
            return cast(None | str, data)

        merchant_refund_reference = _parse_merchant_refund_reference(d.pop("merchantRefundReference"))


        operation_id = d.pop("operationId")

        payment_intent_id = d.pop("paymentIntentId")

        def _parse_refunded_at(data: object) -> None | str:
            if data is None:
                return data
            return cast(None | str, data)

        refunded_at = _parse_refunded_at(d.pop("refundedAt"))


        status = RefundViewStatus(d.pop("status"))




        refund_view = cls(
            amount=amount,
            created_at=created_at,
            currency=currency,
            failure_code=failure_code,
            id=id,
            merchant_refund_reference=merchant_refund_reference,
            operation_id=operation_id,
            payment_intent_id=payment_intent_id,
            refunded_at=refunded_at,
            status=status,
        )


        refund_view.additional_properties = d
        return refund_view

    @property
    def additional_keys(self) -> list[str]:
        return list(self.additional_properties.keys())

    def __getitem__(self, key: str) -> Any:
        return self.additional_properties[key]

    def __setitem__(self, key: str, value: Any) -> None:
        self.additional_properties[key] = value

    def __delitem__(self, key: str) -> None:
        del self.additional_properties[key]

    def __contains__(self, key: str) -> bool:
        return key in self.additional_properties
