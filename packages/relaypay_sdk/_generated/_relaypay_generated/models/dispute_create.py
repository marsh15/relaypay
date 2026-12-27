from __future__ import annotations

from collections.abc import Mapping
from typing import Any, TypeVar, BinaryIO, TextIO, TYPE_CHECKING, Generator

from attrs import define as _attrs_define
from attrs import field as _attrs_field

from ..types import UNSET, Unset

from ..models.dispute_create_reasoncode import DisputeCreateReasoncode
from ..types import UNSET, Unset
from typing import cast
import datetime

if TYPE_CHECKING:
  from ..models.dispute_evidence import DisputeEvidence





T = TypeVar("T", bound="DisputeCreate")



@_attrs_define
class DisputeCreate:
    """ 
        Attributes:
            amount (int):
            due_at (datetime.datetime):
            network_dispute_id (str):
            payment_intent_id (str):
            reason_code (DisputeCreateReasoncode):
            evidence (DisputeEvidence | Unset):
     """

    amount: int
    due_at: datetime.datetime
    network_dispute_id: str
    payment_intent_id: str
    reason_code: DisputeCreateReasoncode
    evidence: DisputeEvidence | Unset = UNSET





    def to_dict(self) -> dict[str, Any]:
        from ..models.dispute_evidence import DisputeEvidence # noqa: PLC0415
        amount = self.amount

        due_at = self.due_at.isoformat()

        network_dispute_id = self.network_dispute_id

        payment_intent_id = self.payment_intent_id

        reason_code = self.reason_code.value

        evidence: dict[str, Any] | Unset = UNSET
        if not isinstance(self.evidence, Unset):
            evidence = self.evidence.to_dict()


        field_dict: dict[str, Any] = {}

        field_dict.update({
            "amount": amount,
            "dueAt": due_at,
            "networkDisputeId": network_dispute_id,
            "paymentIntentId": payment_intent_id,
            "reasonCode": reason_code,
        })
        if evidence is not UNSET:
            field_dict["evidence"] = evidence

        return field_dict



    @classmethod
    def from_dict(cls: type[T], src_dict: Mapping[str, Any]) -> T:
        from ..models.dispute_evidence import DisputeEvidence # noqa: PLC0415
        d = dict(src_dict)
        amount = d.pop("amount")

        due_at = datetime.datetime.fromisoformat(d.pop("dueAt"))




        network_dispute_id = d.pop("networkDisputeId")

        payment_intent_id = d.pop("paymentIntentId")

        reason_code = DisputeCreateReasoncode(d.pop("reasonCode"))




        _evidence = d.pop("evidence", UNSET)
        evidence: DisputeEvidence | Unset
        if isinstance(_evidence,  Unset):
            evidence = UNSET
        else:
            evidence = DisputeEvidence.from_dict(_evidence)




        dispute_create = cls(
            amount=amount,
            due_at=due_at,
            network_dispute_id=network_dispute_id,
            payment_intent_id=payment_intent_id,
            reason_code=reason_code,
            evidence=evidence,
        )

        return dispute_create

