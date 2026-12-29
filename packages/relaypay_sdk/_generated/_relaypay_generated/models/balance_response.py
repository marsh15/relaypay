from __future__ import annotations

from collections.abc import Mapping
from typing import Any, TypeVar, BinaryIO, TextIO, TYPE_CHECKING, Generator

from attrs import define as _attrs_define
from attrs import field as _attrs_field

from ..types import UNSET, Unset







T = TypeVar("T", bound="BalanceResponse")



@_attrs_define
class BalanceResponse:
    """ Balances for one merchant account in minor currency units.

        Attributes:
            available (int):
            currency (str):
            merchant_account_id (str):
            payout_eligible (int):
            pending (int):
            receivable (int):
            reserved (int):
     """

    available: int
    currency: str
    merchant_account_id: str
    payout_eligible: int
    pending: int
    receivable: int
    reserved: int
    additional_properties: dict[str, Any] = _attrs_field(init=False, factory=dict)





    def to_dict(self) -> dict[str, Any]:
        available = self.available

        currency = self.currency

        merchant_account_id = self.merchant_account_id

        payout_eligible = self.payout_eligible

        pending = self.pending

        receivable = self.receivable

        reserved = self.reserved


        field_dict: dict[str, Any] = {}
        field_dict.update(self.additional_properties)
        field_dict.update({
            "available": available,
            "currency": currency,
            "merchantAccountId": merchant_account_id,
            "payoutEligible": payout_eligible,
            "pending": pending,
            "receivable": receivable,
            "reserved": reserved,
        })

        return field_dict



    @classmethod
    def from_dict(cls: type[T], src_dict: Mapping[str, Any]) -> T:
        d = dict(src_dict)
        available = d.pop("available")

        currency = d.pop("currency")

        merchant_account_id = d.pop("merchantAccountId")

        payout_eligible = d.pop("payoutEligible")

        pending = d.pop("pending")

        receivable = d.pop("receivable")

        reserved = d.pop("reserved")

        balance_response = cls(
            available=available,
            currency=currency,
            merchant_account_id=merchant_account_id,
            payout_eligible=payout_eligible,
            pending=pending,
            receivable=receivable,
            reserved=reserved,
        )


        balance_response.additional_properties = d
        return balance_response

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
