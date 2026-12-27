from __future__ import annotations

from collections.abc import Mapping
from typing import Any, TypeVar, BinaryIO, TextIO, TYPE_CHECKING, Generator

from attrs import define as _attrs_define
from attrs import field as _attrs_field

from ..types import UNSET, Unset

from ..models.operation_result_status import OperationResultStatus
from typing import cast
from typing import Literal, cast






T = TypeVar("T", bound="OperationResult")



@_attrs_define
class OperationResult:
    """ The final outcome. Repeating the request returns exactly these bytes.

        Attributes:
            amount (int):
            currency (Literal['INR']):
            failure_code (None | str):
            operation_id (str):
            payment_intent_id (str):
            resource_id (str):
            status (OperationResultStatus):
     """

    amount: int
    currency: Literal['INR']
    failure_code: None | str
    operation_id: str
    payment_intent_id: str
    resource_id: str
    status: OperationResultStatus
    additional_properties: dict[str, Any] = _attrs_field(init=False, factory=dict)





    def to_dict(self) -> dict[str, Any]:
        amount = self.amount

        currency = self.currency

        failure_code: None | str
        failure_code = self.failure_code

        operation_id = self.operation_id

        payment_intent_id = self.payment_intent_id

        resource_id = self.resource_id

        status = self.status.value


        field_dict: dict[str, Any] = {}
        field_dict.update(self.additional_properties)
        field_dict.update({
            "amount": amount,
            "currency": currency,
            "failureCode": failure_code,
            "operationId": operation_id,
            "paymentIntentId": payment_intent_id,
            "resourceId": resource_id,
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

        def _parse_failure_code(data: object) -> None | str:
            if data is None:
                return data
            return cast(None | str, data)

        failure_code = _parse_failure_code(d.pop("failureCode"))


        operation_id = d.pop("operationId")

        payment_intent_id = d.pop("paymentIntentId")

        resource_id = d.pop("resourceId")

        status = OperationResultStatus(d.pop("status"))




        operation_result = cls(
            amount=amount,
            currency=currency,
            failure_code=failure_code,
            operation_id=operation_id,
            payment_intent_id=payment_intent_id,
            resource_id=resource_id,
            status=status,
        )


        operation_result.additional_properties = d
        return operation_result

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
