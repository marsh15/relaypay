from __future__ import annotations

from collections.abc import Mapping
from typing import Any, TypeVar, BinaryIO, TextIO, TYPE_CHECKING, Generator

from attrs import define as _attrs_define
from attrs import field as _attrs_field

from ..types import UNSET, Unset







T = TypeVar("T", bound="StreamedStatementImport")



@_attrs_define
class StreamedStatementImport:
    """ What the streamed statement import answers, on creation and on replay.

        Attributes:
            algorithm_version (int):
            id (str):
            run_id (str):
            run_status (str):
            sha256 (str):
     """

    algorithm_version: int
    id: str
    run_id: str
    run_status: str
    sha256: str
    additional_properties: dict[str, Any] = _attrs_field(init=False, factory=dict)





    def to_dict(self) -> dict[str, Any]:
        algorithm_version = self.algorithm_version

        id = self.id

        run_id = self.run_id

        run_status = self.run_status

        sha256 = self.sha256


        field_dict: dict[str, Any] = {}
        field_dict.update(self.additional_properties)
        field_dict.update({
            "algorithmVersion": algorithm_version,
            "id": id,
            "runId": run_id,
            "runStatus": run_status,
            "sha256": sha256,
        })

        return field_dict



    @classmethod
    def from_dict(cls: type[T], src_dict: Mapping[str, Any]) -> T:
        d = dict(src_dict)
        algorithm_version = d.pop("algorithmVersion")

        id = d.pop("id")

        run_id = d.pop("runId")

        run_status = d.pop("runStatus")

        sha256 = d.pop("sha256")

        streamed_statement_import = cls(
            algorithm_version=algorithm_version,
            id=id,
            run_id=run_id,
            run_status=run_status,
            sha256=sha256,
        )


        streamed_statement_import.additional_properties = d
        return streamed_statement_import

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
