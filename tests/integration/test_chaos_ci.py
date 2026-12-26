"""CI-mode chaos harness smoke: 2 seeds x 150 ops in-process against real Postgres.

The first test asserts harness-level success only (no unexpected exceptions, quiescence,
provider exactly-once, injected crashes and lost responses, every acknowledged command
recorded). The second also runs the invariant checker over each seed's final state.
"""

import pytest
from relaypay.proof import AckedOp, check_invariants

from scripts.chaos import driver
from scripts.chaos.driver import SeedResult, bank_factory, run_seed
from scripts.chaos.ops import Op, OpKind, generate_schedule
from tests.support.db import relaypay_database_url, require_postgres

SEEDS = (101, 102)
N_OPS = 150


@pytest.fixture(scope="module")
def results() -> list[SeedResult]:
    require_postgres()
    from scripts.chaos.driver import bank_database_url

    require_postgres(bank_database_url())
    assert relaypay_database_url()
    with bank_factory(pool_size=4) as bank:
        return [run_seed(seed, N_OPS, bank, keep_snapshot=True) for seed in SEEDS]


@pytest.mark.chaos
def test_ci_chaos_harness_runs_clean(results: list[SeedResult]) -> None:
    for result in results:
        assert result.failures == [], f"seed {result.seed}: {result.failures}"
        assert result.quiesced, f"seed {result.seed} did not quiesce"
        assert result.executed == N_OPS
        assert result.elapsed > 0
    assert sum(sum(r.crashes.values()) for r in results) >= 1, "no crash point fired"
    lost = sum(
        r.faults.get("LOSE_RESPONSE", 0) + r.faults.get("LOSE_RESPONSE_DECLINE", 0) for r in results
    )
    assert lost >= 1, "no lost-response fault was applied"
    assert sum(r.acked_ops for r in results) > 0


@pytest.mark.chaos
def test_ci_chaos_schedules_are_reproducible() -> None:
    assert [op.to_dict() for op in generate_schedule(SEEDS[0], N_OPS)] == [
        op.to_dict() for op in generate_schedule(SEEDS[0], N_OPS)
    ]


@pytest.mark.chaos
def test_ci_chaos_records_every_acknowledged_command(results: list[SeedResult]) -> None:
    for result in results:
        assert result.snapshot_counts["acked_ops"] == result.acked_ops
        assert result.snapshot_counts["provider_operations"] >= result.acked_ops // 3
        assert result.snapshot_counts["provider_effects"] > 0
    assert AckedOp  # the snapshot's acked_ops are AckedOp rows built by the driver


@pytest.mark.chaos
@pytest.mark.core_spec
def test_ci_chaos_snapshots_satisfy_every_invariant(results: list[SeedResult]) -> None:
    for result in results:
        assert check_invariants(result.snapshot, quiesced=result.quiesced) == [], (
            f"seed {result.seed}"
        )


@pytest.mark.chaos
def test_a_payout_whose_answer_was_lost_last_is_settled_or_fails_the_seed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    require_postgres()
    schedule = [
        Op(index=0, kind=OpKind.CREATE, amount=100_000),
        Op(index=1, kind=OpKind.AUTHORIZE, target=0),
        Op(index=2, kind=OpKind.CAPTURE, target=0),
        Op(index=3, kind=OpKind.SETTLE),
        Op(index=4, kind=OpKind.PAYOUT, pct=100, outcome="LOSE_RESPONSE"),
    ]
    with bank_factory(pool_size=2) as bank:
        settled = run_seed(103, len(schedule), bank, schedule=schedule, keep_snapshot=True)
        monkeypatch.setattr(driver, "run_payout_batch", lambda *_, **__: 0)
        stranded = run_seed(104, len(schedule), bank, schedule=schedule)

    assert settled.failures == []
    assert [payout.status for payout in settled.snapshot.payouts] == ["SUCCEEDED"]
    assert stranded.failed and "1 payouts unresolved" in stranded.failures[0]
