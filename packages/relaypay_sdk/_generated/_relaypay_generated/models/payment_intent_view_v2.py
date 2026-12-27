from __future__ import annotations

from collections.abc import Mapping
from typing import Any, TypeVar, BinaryIO, TextIO, TYPE_CHECKING, Generator

from attrs import define as _attrs_define
from attrs import field as _attrs_field

from ..types import UNSET, Unset

from ..models.payment_intent_view_v2_status import PaymentIntentViewV2Status
from typing import cast
from typing import Literal, cast

if TYPE_CHECKING:
  from ..models.authorization_view import AuthorizationView
  from ..models.capture_view import CaptureView
  from ..models.void_view import VoidView





T = TypeVar("T", bound="PaymentIntentViewV2")



@_attrs_define
class PaymentIntentViewV2:
    """ 
        Attributes:
            amount (int):
            authorization (AuthorizationView | None):
            capture (CaptureView | None):
            captured_amount (int):
            currency (Literal['INR']):
            id (str):
            merchant_reference (str):
            refundable_amount (int):
            reserved_or_refunded_amount (int):
            status (PaymentIntentViewV2Status):
            status_version (int):
            void (None | VoidView):
     """

    amount: int
    authorization: AuthorizationView | None
    capture: CaptureView | None
    captured_amount: int
    currency: Literal['INR']
    id: str
    merchant_reference: str
    refundable_amount: int
    reserved_or_refunded_amount: int
    status: PaymentIntentViewV2Status
    status_version: int
    void: None | VoidView
    additional_properties: dict[str, Any] = _attrs_field(init=False, factory=dict)





    def to_dict(self) -> dict[str, Any]:
        from ..models.authorization_view import AuthorizationView # noqa: PLC0415
        from ..models.capture_view import CaptureView # noqa: PLC0415
        from ..models.void_view import VoidView # noqa: PLC0415
        amount = self.amount

        authorization: dict[str, Any] | None
        if isinstance(self.authorization, AuthorizationView):
            authorization = self.authorization.to_dict()
        else:
            authorization = self.authorization

        capture: dict[str, Any] | None
        if isinstance(self.capture, CaptureView):
            capture = self.capture.to_dict()
        else:
            capture = self.capture

        captured_amount = self.captured_amount

        currency = self.currency

        id = self.id

        merchant_reference = self.merchant_reference

        refundable_amount = self.refundable_amount

        reserved_or_refunded_amount = self.reserved_or_refunded_amount

        status = self.status.value

        status_version = self.status_version

        void: dict[str, Any] | None
        if isinstance(self.void, VoidView):
            void = self.void.to_dict()
        else:
            void = self.void


        field_dict: dict[str, Any] = {}
        field_dict.update(self.additional_properties)
        field_dict.update({
            "amount": amount,
            "authorization": authorization,
            "capture": capture,
            "capturedAmount": captured_amount,
            "currency": currency,
            "id": id,
            "merchantReference": merchant_reference,
            "refundableAmount": refundable_amount,
            "reservedOrRefundedAmount": reserved_or_refunded_amount,
            "status": status,
            "statusVersion": status_version,
            "void": void,
        })

        return field_dict



    @classmethod
    def from_dict(cls: type[T], src_dict: Mapping[str, Any]) -> T:
        from ..models.authorization_view import AuthorizationView # noqa: PLC0415
        from ..models.capture_view import CaptureView # noqa: PLC0415
        from ..models.void_view import VoidView # noqa: PLC0415
        d = dict(src_dict)
        amount = d.pop("amount")

        def _parse_authorization(data: object) -> AuthorizationView | None:
            if data is None:
                return data
            try:
                if not isinstance(data, dict):
                    raise TypeError()
                authorization_type_0 = AuthorizationView.from_dict(data)



                return authorization_type_0
            except (TypeError, ValueError, AttributeError, KeyError):
                pass
            return cast(AuthorizationView | None, data)

        authorization = _parse_authorization(d.pop("authorization"))


        def _parse_capture(data: object) -> CaptureView | None:
            if data is None:
                return data
            try:
                if not isinstance(data, dict):
                    raise TypeError()
                capture_type_0 = CaptureView.from_dict(data)



                return capture_type_0
            except (TypeError, ValueError, AttributeError, KeyError):
                pass
            return cast(CaptureView | None, data)

        capture = _parse_capture(d.pop("capture"))


        captured_amount = d.pop("capturedAmount")

        currency = cast(Literal['INR'] , d.pop("currency"))
        if currency != 'INR':
            raise ValueError(f"currency must match const 'INR', got '{currency}'")

        id = d.pop("id")

        merchant_reference = d.pop("merchantReference")

        refundable_amount = d.pop("refundableAmount")

        reserved_or_refunded_amount = d.pop("reservedOrRefundedAmount")

        status = PaymentIntentViewV2Status(d.pop("status"))




        status_version = d.pop("statusVersion")

        def _parse_void(data: object) -> None | VoidView:
            if data is None:
                return data
            try:
                if not isinstance(data, dict):
                    raise TypeError()
                void_type_0 = VoidView.from_dict(data)



                return void_type_0
            except (TypeError, ValueError, AttributeError, KeyError):
                pass
            return cast(None | VoidView, data)

        void = _parse_void(d.pop("void"))


        payment_intent_view_v2 = cls(
            amount=amount,
            authorization=authorization,
            capture=capture,
            captured_amount=captured_amount,
            currency=currency,
            id=id,
            merchant_reference=merchant_reference,
            refundable_amount=refundable_amount,
            reserved_or_refunded_amount=reserved_or_refunded_amount,
            status=status,
            status_version=status_version,
            void=void,
        )


        payment_intent_view_v2.additional_properties = d
        return payment_intent_view_v2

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
