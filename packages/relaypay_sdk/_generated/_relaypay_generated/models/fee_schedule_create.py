from __future__ import annotations

from collections.abc import Mapping
from typing import Any, TypeVar, BinaryIO, TextIO, TYPE_CHECKING, Generator

from attrs import define as _attrs_define
from attrs import field as _attrs_field

from ..types import UNSET, Unset

from ..types import UNSET, Unset
from typing import cast
import datetime






T = TypeVar("T", bound="FeeScheduleCreate")



@_attrs_define
class FeeScheduleCreate:
    """ The platform fee on captures from now on, or from ``effectiveFrom``.

        Attributes:
            mdr_bps (int):
            effective_from (datetime.datetime | None | Unset):
            fixed_paise (int | Unset):  Default: 0.
            gst_bps (int | Unset):  Default: 1800.
            max_fee_paise (int | None | Unset):
            min_fee_paise (int | None | Unset):
     """

    mdr_bps: int
    effective_from: datetime.datetime | None | Unset = UNSET
    fixed_paise: int | Unset = 0
    gst_bps: int | Unset = 1800
    max_fee_paise: int | None | Unset = UNSET
    min_fee_paise: int | None | Unset = UNSET





    def to_dict(self) -> dict[str, Any]:
        mdr_bps = self.mdr_bps

        effective_from: None | str | Unset
        if isinstance(self.effective_from, Unset):
            effective_from = UNSET
        elif isinstance(self.effective_from, datetime.datetime):
            effective_from = self.effective_from.isoformat()
        else:
            effective_from = self.effective_from

        fixed_paise = self.fixed_paise

        gst_bps = self.gst_bps

        max_fee_paise: int | None | Unset
        if isinstance(self.max_fee_paise, Unset):
            max_fee_paise = UNSET
        else:
            max_fee_paise = self.max_fee_paise

        min_fee_paise: int | None | Unset
        if isinstance(self.min_fee_paise, Unset):
            min_fee_paise = UNSET
        else:
            min_fee_paise = self.min_fee_paise


        field_dict: dict[str, Any] = {}

        field_dict.update({
            "mdrBps": mdr_bps,
        })
        if effective_from is not UNSET:
            field_dict["effectiveFrom"] = effective_from
        if fixed_paise is not UNSET:
            field_dict["fixedPaise"] = fixed_paise
        if gst_bps is not UNSET:
            field_dict["gstBps"] = gst_bps
        if max_fee_paise is not UNSET:
            field_dict["maxFeePaise"] = max_fee_paise
        if min_fee_paise is not UNSET:
            field_dict["minFeePaise"] = min_fee_paise

        return field_dict



    @classmethod
    def from_dict(cls: type[T], src_dict: Mapping[str, Any]) -> T:
        d = dict(src_dict)
        mdr_bps = d.pop("mdrBps")

        def _parse_effective_from(data: object) -> datetime.datetime | None | Unset:
            if data is None:
                return data
            if isinstance(data, Unset):
                return data
            try:
                if not isinstance(data, str):
                    raise TypeError()
                effective_from_type_0 = datetime.datetime.fromisoformat(data)



                return effective_from_type_0
            except (TypeError, ValueError, AttributeError, KeyError):
                pass
            return cast(datetime.datetime | None | Unset, data)

        effective_from = _parse_effective_from(d.pop("effectiveFrom", UNSET))


        fixed_paise = d.pop("fixedPaise", UNSET)

        gst_bps = d.pop("gstBps", UNSET)

        def _parse_max_fee_paise(data: object) -> int | None | Unset:
            if data is None:
                return data
            if isinstance(data, Unset):
                return data
            return cast(int | None | Unset, data)

        max_fee_paise = _parse_max_fee_paise(d.pop("maxFeePaise", UNSET))


        def _parse_min_fee_paise(data: object) -> int | None | Unset:
            if data is None:
                return data
            if isinstance(data, Unset):
                return data
            return cast(int | None | Unset, data)

        min_fee_paise = _parse_min_fee_paise(d.pop("minFeePaise", UNSET))


        fee_schedule_create = cls(
            mdr_bps=mdr_bps,
            effective_from=effective_from,
            fixed_paise=fixed_paise,
            gst_bps=gst_bps,
            max_fee_paise=max_fee_paise,
            min_fee_paise=min_fee_paise,
        )

        return fee_schedule_create

