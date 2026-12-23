"""TLC counterexamples replayed on the unmodified simulator (no Java needed).

results/traces/*.json hold the states TLC printed; ``run.py`` rewrites them.
"""

from copy import deepcopy
from dataclasses import replace
from pathlib import Path

import pytest
from baseline import BASELINE
from bridge import INSTALL_TICK, record_run, replay_counterexample
from instances import four_robot_simulator
from python_evidence import backlog_run, blocking_shape, seeded_simulator

from mapf_splice.lifelong import LifelongRunConfig, run_lifelong_validation
from mapf_splice.recovery import RecoveryState
from mapf_splice.trace import EventKind

TRACES = Path(__file__).resolve().parents[1] / "results" / "traces"
P4, D1 = (14, 4), (2, 10)
SCOPE = {"R1", "R2", "R3"}


def mutual_wait():
    return replay_counterexample(TRACES / "L-hero-next.json", (P4, D1))


def test_control_run_completes_when_r4_gets_no_further_task() -> None:
    _instance, states, ticks = record_run(four_robot_simulator(), 60)
    assert ticks[0] == INSTALL_TICK
    assert (ticks[-1], states[-1]["rstate"]) == (34, "COMPLETED")


def test_mutual_wait_counterexample_is_a_real_run() -> None:
    replay = mutual_wait()
    assert replay.mismatches() == []
    assert len(replay.model) == 77
    assert replay.release_tick == 21
    sim, first_event = replay.sim, len(replay.sim.trace.events)
    frozen = {r: robot.position for r, robot in sim.world.robots.items()}
    for _ in range(200):
        sim.tick()
    kinds = {e.kind for e in sim.trace.events[first_event:]}
    assert {r: robot.position for r, robot in sim.world.robots.items()} == frozen
    assert EventKind.RECOVERY_ADMISSION_EXTERNAL_WAIT in kinds
    assert not kinds & {
        EventKind.ACTION_STARTED,
        EventKind.RECOVERY_ADMISSION_STALLED,
        EventKind.RECOVERY_ADMISSION_FAILED,
        EventKind.RECOVERY_COMPLETED,
    }
    assert sim.deadlock_controller.containment.recovery_state is RecoveryState.EXECUTING
    assert blocking_shape(sim, SCOPE, 3) == "participant/outsider cycle"


def test_tlc_found_the_run_that_workload_seed_1_produces() -> None:
    """TLC knows no seeds; it only knows that R4 may get this task at some tick."""
    replay = mutual_wait()
    _instance, states, ticks = record_run(seeded_simulator(1, 3, 40), 40)
    count = len(replay.model)
    assert states[:count] == replay.model
    assert ticks[:count] == replay.ticks


def test_repository_runner_reports_the_same_freeze_only_as_a_timeout() -> None:
    """Checked-in four-robot config with two numbers changed; public API only."""
    path = BASELINE / "validation/lifelong/four-robot-nonparticipant.json"
    config = replace(
        LifelongRunConfig.from_json(path), workload_seed=1, release_until_tick=40
    )
    summary = run_lifelong_validation(config).summary
    assert summary["termination_reason"] == "no-progress-timeout"
    assert summary["recoveries_installed"] == 1
    assert summary["recoveries_completed"] == 0
    assert summary["recovery_stalls"] == 0
    assert summary["invariant_violation_count"] == 0
    # Undecided for 120 ticks although the cycle exists from tick 28 on.
    assert summary["final_tick"] - summary["last_progress_tick"] == 120


def test_starvation_counterexample_is_a_real_run() -> None:
    replay = replay_counterexample(
        TRACES / "L-hero-shuttle.json", ((13, 16), (12, 16)), backlog=20, loop_from=3
    )
    assert replay.mismatches() == []
    # The lasso is made of whole ticks in which R4 really moves.
    cycle = replay.python[replay.cycle_start:]
    assert len(cycle) % 5 == 0
    assert len({s["pos"]["R4"] for s in cycle}) == 2
    assert len({tuple(sorted(s["done"].items()))[:3] for s in cycle}) == 1


@pytest.mark.parametrize(("trips", "completed"), [(5, 38), (10, 53), (20, 83)])
def test_recovery_delay_grows_with_the_normal_backlog(trips, completed) -> None:
    assert backlog_run((trips, True))["recovery_completed_tick"] == completed
    assert backlog_run((trips, False))["recovery_completed_tick"] is None


@pytest.mark.parametrize("key", ["pos", "ledger", "gen", "rstate"])
def test_comparison_would_notice_a_difference(key) -> None:
    """Negative control for the two replay tests above."""
    replay = mutual_wait()
    broken = deepcopy(replay.python[40])
    broken[key] = "tampered"
    replay.python[40] = broken
    assert replay.mismatches() == [(40, key)]
