from __future__ import annotations

from collections.abc import Mapping
from typing import Any, TypeVar, BinaryIO, TextIO, TYPE_CHECKING, Generator

from attrs import define as _attrs_define
from attrs import field as _attrs_field

from ..types import UNSET, Unset

from ..models.payment_intent_summary_v2_status import PaymentIntentSummaryV2Status
from typing import Literal, cast






T = TypeVar("T", bound="PaymentIntentSummaryV2")



@_attrs_define
class PaymentIntentSummaryV2:
    """ 
        Attributes:
            amount (int):
            created_at (str):
            currency (Literal['INR']):
            customer_id (str):
            id (str):
            merchant_reference (str):
            status (PaymentIntentSummaryV2Status):
     """

    amount: int
    created_at: str
    currency: Literal['INR']
    customer_id: str
    id: str
    merchant_reference: str
    status: PaymentIntentSummaryV2Status
    additional_properties: dict[str, Any] = _attrs_field(init=False, factory=dict)





    def to_dict(self) -> dict[str, Any]:
        amount = self.amount

        created_at = self.created_at

        currency = self.currency

        customer_id = self.customer_id

        id = self.id

        merchant_reference = self.merchant_reference

        status = self.status.value


        field_dict: dict[str, Any] = {}
        field_dict.update(self.additional_properties)
        field_dict.update({
            "amount": amount,
            "createdAt": created_at,
            "currency": currency,
            "customerId": customer_id,
            "id": id,
            "merchantReference": merchant_reference,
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

        customer_id = d.pop("customerId")

        id = d.pop("id")

        merchant_reference = d.pop("merchantReference")

        status = PaymentIntentSummaryV2Status(d.pop("status"))




        payment_intent_summary_v2 = cls(
            amount=amount,
            created_at=created_at,
            currency=currency,
            customer_id=customer_id,
            id=id,
            merchant_reference=merchant_reference,
            status=status,
        )


        payment_intent_summary_v2.additional_properties = d
        return payment_intent_summary_v2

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
