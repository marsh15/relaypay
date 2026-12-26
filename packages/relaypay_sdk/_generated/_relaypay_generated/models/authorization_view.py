from __future__ import annotations

from collections.abc import Mapping
from typing import Any, TypeVar, BinaryIO, TextIO, TYPE_CHECKING, Generator

from attrs import define as _attrs_define
from attrs import field as _attrs_field

from ..types import UNSET, Unset

from ..types import UNSET, Unset
from typing import cast

if TYPE_CHECKING:
  from ..models.authorization_view_next_action_type_0 import AuthorizationViewNextActionType0





T = TypeVar("T", bound="AuthorizationView")



@_attrs_define
class AuthorizationView:
    """ 
        Attributes:
            amount (int):
            expires_at (None | str):
            hold_seconds (int):
            id (str):
            status (str):
            next_action (AuthorizationViewNextActionType0 | None | Unset):
     """

    amount: int
    expires_at: None | str
    hold_seconds: int
    id: str
    status: str
    next_action: AuthorizationViewNextActionType0 | None | Unset = UNSET
    additional_properties: dict[str, Any] = _attrs_field(init=False, factory=dict)





    def to_dict(self) -> dict[str, Any]:
        from ..models.authorization_view_next_action_type_0 import AuthorizationViewNextActionType0 # noqa: PLC0415
        amount = self.amount

        expires_at: None | str
        expires_at = self.expires_at

        hold_seconds = self.hold_seconds

        id = self.id

        status = self.status

        next_action: dict[str, Any] | None | Unset
        if isinstance(self.next_action, Unset):
            next_action = UNSET
        elif isinstance(self.next_action, AuthorizationViewNextActionType0):
            next_action = self.next_action.to_dict()
        else:
            next_action = self.next_action


        field_dict: dict[str, Any] = {}
        field_dict.update(self.additional_properties)
        field_dict.update({
            "amount": amount,
            "expiresAt": expires_at,
            "holdSeconds": hold_seconds,
            "id": id,
            "status": status,
        })
        if next_action is not UNSET:
            field_dict["nextAction"] = next_action

        return field_dict



    @classmethod
    def from_dict(cls: type[T], src_dict: Mapping[str, Any]) -> T:
        from ..models.authorization_view_next_action_type_0 import AuthorizationViewNextActionType0 # noqa: PLC0415
        d = dict(src_dict)
        amount = d.pop("amount")

        def _parse_expires_at(data: object) -> None | str:
            if data is None:
                return data
            return cast(None | str, data)

        expires_at = _parse_expires_at(d.pop("expiresAt"))


        hold_seconds = d.pop("holdSeconds")

        id = d.pop("id")

        status = d.pop("status")

        def _parse_next_action(data: object) -> AuthorizationViewNextActionType0 | None | Unset:
            if data is None:
                return data
            if isinstance(data, Unset):
                return data
            try:
                if not isinstance(data, dict):
                    raise TypeError()
                next_action_type_0 = AuthorizationViewNextActionType0.from_dict(data)



                return next_action_type_0
            except (TypeError, ValueError, AttributeError, KeyError):
                pass
            return cast(AuthorizationViewNextActionType0 | None | Unset, data)

        next_action = _parse_next_action(d.pop("nextAction", UNSET))


        authorization_view = cls(
            amount=amount,
            expires_at=expires_at,
            hold_seconds=hold_seconds,
            id=id,
            status=status,
            next_action=next_action,
        )


        authorization_view.additional_properties = d
        return authorization_view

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
