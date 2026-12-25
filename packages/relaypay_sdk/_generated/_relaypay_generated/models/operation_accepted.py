from __future__ import annotations

from collections.abc import Mapping
from typing import Any, TypeVar, BinaryIO, TextIO, TYPE_CHECKING, Generator

from attrs import define as _attrs_define
from attrs import field as _attrs_field

from ..types import UNSET, Unset

from ..models.operation_accepted_status import OperationAcceptedStatus
from typing import cast






T = TypeVar("T", bound="OperationAccepted")



@_attrs_define
class OperationAccepted:
    """ The command is recorded and the provider has not given its final answer yet.

        Attributes:
            operation_id (str):
            resource_id (str):
            review_reason (None | str):
            status (OperationAcceptedStatus):
     """

    operation_id: str
    resource_id: str
    review_reason: None | str
    status: OperationAcceptedStatus
    additional_properties: dict[str, Any] = _attrs_field(init=False, factory=dict)





    def to_dict(self) -> dict[str, Any]:
        operation_id = self.operation_id

        resource_id = self.resource_id

        review_reason: None | str
        review_reason = self.review_reason

        status = self.status.value


        field_dict: dict[str, Any] = {}
        field_dict.update(self.additional_properties)
        field_dict.update({
            "operationId": operation_id,
            "resourceId": resource_id,
            "reviewReason": review_reason,
            "status": status,
        })

        return field_dict



    @classmethod
    def from_dict(cls: type[T], src_dict: Mapping[str, Any]) -> T:
        d = dict(src_dict)
        operation_id = d.pop("operationId")

        resource_id = d.pop("resourceId")

        def _parse_review_reason(data: object) -> None | str:
            if data is None:
                return data
            return cast(None | str, data)

        review_reason = _parse_review_reason(d.pop("reviewReason"))


        status = OperationAcceptedStatus(d.pop("status"))




        operation_accepted = cls(
            operation_id=operation_id,
            resource_id=resource_id,
            review_reason=review_reason,
            status=status,
        )


        operation_accepted.additional_properties = d
        return operation_accepted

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
