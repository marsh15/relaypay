from __future__ import annotations

from collections.abc import Mapping
from typing import Any, TypeVar, BinaryIO, TextIO, TYPE_CHECKING, Generator

from attrs import define as _attrs_define
from attrs import field as _attrs_field

from ..types import UNSET, Unset







T = TypeVar("T", bound="ResponseGetReconciliationMismatchApiAdminV1EnvironmentsEnvironmentIdReconciliationMismatchesMismatchIdGet")



@_attrs_define
class ResponseGetReconciliationMismatchApiAdminV1EnvironmentsEnvironmentIdReconciliationMismatchesMismatchIdGet:
    

    additional_properties: dict[str, Any] = _attrs_field(init=False, factory=dict)





    def to_dict(self) -> dict[str, Any]:
        
        field_dict: dict[str, Any] = {}
        field_dict.update(self.additional_properties)

        return field_dict



    @classmethod
    def from_dict(cls: type[T], src_dict: Mapping[str, Any]) -> T:
        d = dict(src_dict)
        response_get_reconciliation_mismatch_api_admin_v1_environments_environment_id_reconciliation_mismatches_mismatch_id_get = cls(
        )


        response_get_reconciliation_mismatch_api_admin_v1_environments_environment_id_reconciliation_mismatches_mismatch_id_get.additional_properties = d
        return response_get_reconciliation_mismatch_api_admin_v1_environments_environment_id_reconciliation_mismatches_mismatch_id_get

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
