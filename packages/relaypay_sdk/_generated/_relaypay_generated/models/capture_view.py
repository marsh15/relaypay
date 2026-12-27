from __future__ import annotations

from collections.abc import Mapping
from typing import Any, TypeVar, BinaryIO, TextIO, TYPE_CHECKING, Generator

from attrs import define as _attrs_define
from attrs import field as _attrs_field

from ..types import UNSET, Unset







T = TypeVar("T", bound="CaptureView")



@_attrs_define
class CaptureView:
    """ 
        Attributes:
            amount (int):
            fee_amount (int):
            gst_amount (int):
            id (str):
            net_amount (int):
            status (str):
     """

    amount: int
    fee_amount: int
    gst_amount: int
    id: str
    net_amount: int
    status: str
    additional_properties: dict[str, Any] = _attrs_field(init=False, factory=dict)





    def to_dict(self) -> dict[str, Any]:
        amount = self.amount

        fee_amount = self.fee_amount

        gst_amount = self.gst_amount

        id = self.id

        net_amount = self.net_amount

        status = self.status


        field_dict: dict[str, Any] = {}
        field_dict.update(self.additional_properties)
        field_dict.update({
            "amount": amount,
            "feeAmount": fee_amount,
            "gstAmount": gst_amount,
            "id": id,
            "netAmount": net_amount,
            "status": status,
        })

        return field_dict



    @classmethod
    def from_dict(cls: type[T], src_dict: Mapping[str, Any]) -> T:
        d = dict(src_dict)
        amount = d.pop("amount")

        fee_amount = d.pop("feeAmount")

        gst_amount = d.pop("gstAmount")

        id = d.pop("id")

        net_amount = d.pop("netAmount")

        status = d.pop("status")

        capture_view = cls(
            amount=amount,
            fee_amount=fee_amount,
            gst_amount=gst_amount,
            id=id,
            net_amount=net_amount,
            status=status,
        )


        capture_view.additional_properties = d
        return capture_view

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
