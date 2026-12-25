from __future__ import annotations

from collections.abc import Mapping
from typing import Any, TypeVar, BinaryIO, TextIO, TYPE_CHECKING, Generator

from attrs import define as _attrs_define
from attrs import field as _attrs_field

from ..types import UNSET, Unset

from typing import cast






T = TypeVar("T", bound="CustomerView")



@_attrs_define
class CustomerView:
    """ 
        Attributes:
            created_at (str):
            display_name (None | str):
            id (str):
            merchant_customer_reference (str):
     """

    created_at: str
    display_name: None | str
    id: str
    merchant_customer_reference: str
    additional_properties: dict[str, Any] = _attrs_field(init=False, factory=dict)





    def to_dict(self) -> dict[str, Any]:
        created_at = self.created_at

        display_name: None | str
        display_name = self.display_name

        id = self.id

        merchant_customer_reference = self.merchant_customer_reference


        field_dict: dict[str, Any] = {}
        field_dict.update(self.additional_properties)
        field_dict.update({
            "createdAt": created_at,
            "displayName": display_name,
            "id": id,
            "merchantCustomerReference": merchant_customer_reference,
        })

        return field_dict



    @classmethod
    def from_dict(cls: type[T], src_dict: Mapping[str, Any]) -> T:
        d = dict(src_dict)
        created_at = d.pop("createdAt")

        def _parse_display_name(data: object) -> None | str:
            if data is None:
                return data
            return cast(None | str, data)

        display_name = _parse_display_name(d.pop("displayName"))


        id = d.pop("id")

        merchant_customer_reference = d.pop("merchantCustomerReference")

        customer_view = cls(
            created_at=created_at,
            display_name=display_name,
            id=id,
            merchant_customer_reference=merchant_customer_reference,
        )


        customer_view.additional_properties = d
        return customer_view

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
