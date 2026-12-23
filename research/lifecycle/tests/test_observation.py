"""Step 1: look, but do not touch.  Everything here runs v0.1 behaviour."""

from pathlib import Path

import pytest
from kernel import LIVE, obligations
from observe import Observer
from runner import Job, build

from mapf_splice.domain import ActionStatus
from mapf_splice.scenario import load_scenario
from mapf_splice.simulation import DeterministicSimulator
from mapf_splice.workload import SeededTaskStream


def v01(seed: int, *, random_start: bool = True):
    return build(Job("A", seed, random_start=random_start, release_until=150))


def test_packet_table_of_unmet_dependencies() -> None:
    sim, unmet = build(Job("A", 1, frozen=False)), {}
    for tick in range(34):
        sim.tick()
        unmet[tick] = sum(
            sim.world.action(d).status is not ActionStatus.COMPLETED
            for _, d in obligations(sim.world))
    assert [unmet[t] for t in range(18, 27)] == [10, 10, 9, 7, 5, 4, 3, 1, 0]
    active = sim.deadlock_controller.containment
    assert active.recovery_state in LIVE  # still held long after the last one


@pytest.mark.parametrize("seed", range(4))
def test_policy_a_is_the_production_simulator(seed) -> None:
    """The baseline of every comparison is v0.1 itself, observed or not."""
    ours, observer = build(Job("A", seed, frozen=False)), Observer()
    scenario = load_scenario(Path("scenarios/compact-four-robot/scenario.json"))
    theirs = DeterministicSimulator.from_scenario(scenario, committed_horizon=3)
    theirs.task_stream = SeededTaskStream(scenario, seed, 40)
    for _ in range(120):
        ours.tick()
        observer.step(ours.world)
        observer.ripe(ours.world)
        theirs.tick()
        # The study's preview override emits fewer diagnostic events, so the worlds
        # are compared after every tick rather than the traces.
        assert ours.world.robots == theirs.world.robots
        assert ours.world.tasks == theirs.world.tasks
        assert ours.world.plans == theirs.world.plans
        assert (ours.world.reservations.reservation_snapshot()
                == theirs.world.reservations.reservation_snapshot())


def watch(seed: int, until: int):
    sim, observer = v01(seed), Observer()
    while sim.world.tick < until:
        sim.tick()
        observer.step(sim.world)
    active = sim.deadlock_controller.containment
    held = {r for r, _ in active.scope_identity}
    assert active.recovery_state in LIVE
    return sim, observer, held


def names(identity) -> set[str]:
    return {r for r, _ in identity}


def test_independent_second_cycle_goes_unseen() -> None:
    sim, observer, held = watch(8, 14)
    (wait,) = [w for w in observer.ripe(sim.world) if w.kind == "closed-cycle"]
    assert names(wait.members) == {"R2", "R3"} and held == {"R1", "R4"}
    # observe() returns early while an incident is active: no evidence is kept.
    seen = {r for g in sim.deadlock_controller._counts for r, _ in g.scope_identity}
    assert not seen & {"R2", "R3"}


def test_overlapping_second_cycle_goes_unseen() -> None:
    sim, observer, held = watch(2, 22)
    (wait,) = [w for w in observer.ripe(sim.world) if w.kind == "closed-cycle"]
    assert names(wait.members) == {"R2", "R4"} and held == {"R3", "R4"}


def test_parked_blocker_is_not_a_cycle() -> None:
    sim, observer, held = watch(11, 38)
    (wait,) = observer.ripe(sim.world)
    assert wait.kind == "parked"
    assert names(wait.members) == {"R4"} and names(wait.end) == {"R1"}
    assert sim.world.robots["R1"].active_task_id is None


def test_waits_that_clear_are_never_promoted() -> None:
    """Every ripe finding is true now, for the current plan versions."""
    cleared = 0
    for seed in range(8):
        sim, observer = v01(seed), Observer()
        for _ in range(60):
            sim.tick()
            observer.step(sim.world)
            for wait in observer.ripe(sim.world):
                assert all(sim.world.robots[r].plan_version == v
                           for r, v in wait.members + wait.end)
                assert wait.kind != "transient"
        cleared += sum(what == "gone" for _, what, _ in observer.history)
    assert cleared > 20  # the interesting case is common
