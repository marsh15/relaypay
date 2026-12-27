from __future__ import annotations

from collections.abc import Mapping
from typing import Any, TypeVar, BinaryIO, TextIO, TYPE_CHECKING, Generator

from attrs import define as _attrs_define
from attrs import field as _attrs_field

from ..types import UNSET, Unset

from typing import Literal, cast






T = TypeVar("T", bound="CreatedPaymentIntent")



@_attrs_define
class CreatedPaymentIntent:
    """ 
        Attributes:
            amount (int):
            currency (Literal['INR']):
            customer_id (str):
            id (str):
            merchant_reference (str):
            status (Literal['REQUIRES_AUTHORIZATION']):
     """

    amount: int
    currency: Literal['INR']
    customer_id: str
    id: str
    merchant_reference: str
    status: Literal['REQUIRES_AUTHORIZATION']
    additional_properties: dict[str, Any] = _attrs_field(init=False, factory=dict)





    def to_dict(self) -> dict[str, Any]:
        amount = self.amount

        currency = self.currency

        customer_id = self.customer_id

        id = self.id

        merchant_reference = self.merchant_reference

        status = self.status


        field_dict: dict[str, Any] = {}
        field_dict.update(self.additional_properties)
        field_dict.update({
            "amount": amount,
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

        currency = cast(Literal['INR'] , d.pop("currency"))
        if currency != 'INR':
            raise ValueError(f"currency must match const 'INR', got '{currency}'")

        customer_id = d.pop("customerId")

        id = d.pop("id")

        merchant_reference = d.pop("merchantReference")

        status = cast(Literal['REQUIRES_AUTHORIZATION'] , d.pop("status"))
        if status != 'REQUIRES_AUTHORIZATION':
            raise ValueError(f"status must match const 'REQUIRES_AUTHORIZATION', got '{status}'")

        created_payment_intent = cls(
            amount=amount,
            currency=currency,
            customer_id=customer_id,
            id=id,
            merchant_reference=merchant_reference,
            status=status,
        )


        created_payment_intent.additional_properties = d
        return created_payment_intent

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
