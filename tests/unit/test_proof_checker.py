"""The proof checker reports a defect it once repaired or miscounted."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta

from relaypay.proof.invariants import _history_defect, check_invariants
from relaypay.proof.snapshot import _chain_order
from relaypay.proof.snapshot_types import InvariantCode, JournalSnap, PayoutSnap, PostingSnap

from tests.support.snapshots import AVAILABLE, ENV, MERCHANT, ORG, PAYOUT_CLEARING, golden_snapshot

NOW = datetime(2026, 12, 23, tzinfo=UTC)
REVIEW = ("PROCESSING", "REQUIRES_REVIEW", "REVIEW")
SETTLED = ("REQUIRES_REVIEW", "SUCCEEDED", "SETTLED")


def _defect(rows: list[tuple[str | None, str, str, datetime]]) -> str | None:
    ordered = _chain_order(rows)
    return _history_defect("SUCCEEDED", [(i, row[0], row[1]) for i, row in enumerate(ordered)])


def test_rows_written_at_the_same_time_are_read_as_the_walk_they_record() -> None:
    assert _defect([(*SETTLED, NOW), (*REVIEW, NOW)]) is None


def test_rows_written_at_different_times_keep_their_order() -> None:
    rows = [(*SETTLED, NOW), (*REVIEW, NOW + timedelta(seconds=1))]
    assert _chain_order(rows) == rows
    assert _defect(rows) == "transition 0 starts from REQUIRES_REVIEW, expected PROCESSING"


def test_a_tie_is_resolved_from_where_the_earlier_rows_left_the_walk() -> None:
    again = ("REQUIRES_REVIEW", "REQUIRES_REVIEW", "AGAIN", NOW)
    assert _defect([(*REVIEW, NOW - timedelta(seconds=1)), again, (*SETTLED, NOW)]) is None


def test_a_failed_resource_does_not_account_for_a_journal() -> None:
    golden = golden_snapshot()
    snapshot = replace(
        golden,
        payouts=(*golden.payouts, PayoutSnap("po_2", "public_po_2", MERCHANT, 5, "FAILED", "j_p")),
        journals=(
            *golden.journals,
            JournalSnap(
                "j_p", "public_j_p", "PAYOUT", "PAYOUT", "po_2", "INR", ORG, ENV, MERCHANT, None
            ),
        ),
        postings=(
            *golden.postings,
            PostingSnap("j_p", AVAILABLE, "DEBIT", 5),
            PostingSnap("j_p", PAYOUT_CLEARING, "CREDIT", 5),
        ),
    )

    def orphans(status: str) -> list[str]:
        payouts = tuple(
            replace(payout, status=status) if payout.id == "po_2" else payout
            for payout in snapshot.payouts
        )
        return [
            violation.subject
            for violation in check_invariants(replace(snapshot, payouts=payouts), quiesced=True)
            if violation.code == InvariantCode.MISSING_OR_ORPHAN_JOURNAL.value
        ]

    assert orphans("SUCCEEDED") == []
    assert orphans("FAILED") == ["j_p"]
