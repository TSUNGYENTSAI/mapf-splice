"""Regression tests for patches/0001; they fail on the unpatched v0.1 sources.

Not collected by default (no ``test_`` prefix): ``verify_patch.py`` runs this file
against a patched copy.  When the patch is adopted, move it to ``tests/``.
"""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tla"))
from instances import four_robot_simulator, run_to_install  # noqa: E402

from mapf_splice.planning import compile_path  # noqa: E402
from mapf_splice.recovery import RecoveryState  # noqa: E402
from mapf_splice.routing import find_path  # noqa: E402
from mapf_splice.tasking import current_phase_goal  # noqa: E402
from mapf_splice.trace import EventKind  # noqa: E402

SCOPE = ("R1", "R2", "R3")
NORMAL = (EventKind.ADMISSION_ACCEPTED, EventKind.ADMISSION_REJECTED)


def attempts(sim, since: int) -> set[str]:
    return {e.robot_id for e in sim.trace.events[since:] if e.kind in NORMAL}


@pytest.fixture
def stalled():
    sim = four_robot_simulator()
    run_to_install(sim)
    plans = sim.world.plans
    # Not a reachable plan: the existing stall test injects the same dependency.
    plans["R3"].actions[0].dependencies = (plans["R1"].actions[-1].ref,)
    for _ in range(20):
        sim.tick()
        active = sim.deadlock_controller.containment
        if active.recovery_state is RecoveryState.ADMISSION_STALLED:
            return sim
    raise AssertionError("no stall")


def test_stall_is_terminal_and_leaves_the_outsider_alone(stalled) -> None:
    sim, seen = stalled, len(stalled.trace.events)
    frozen = {r: (sim.world.robots[r].position, sim.world.robots[r].plan_version)
              for r in SCOPE}
    outsider = sim.world.robots["R4"].plan_version, sim.world.robots["R4"].position
    for _ in range(12):
        sim.tick()
        active = sim.deadlock_controller.containment
        assert active.recovery_state is RecoveryState.ADMISSION_STALLED
    assert attempts(sim, seen).isdisjoint(SCOPE)
    assert frozen == {
        r: (sim.world.robots[r].position, sim.world.robots[r].plan_version)
        for r in SCOPE}
    now = sim.world.robots["R4"].plan_version, sim.world.robots["R4"].position
    assert now != outsider  # the rest of the fleet went on


def test_unexpected_generation_still_ends_the_incident(stalled) -> None:
    """Also the reset path: fresh plans for the whole group return it to normal."""
    sim, world = stalled, stalled.world
    fresh = {}
    for r in SCOPE:
        route = find_path(world.robots[r].position, current_phase_goal(world, r),
                          is_traversable=sim.is_traversable)
        fresh[r] = compile_path(route.cells, robot_id=r,
                                plan_version=world.robots[r].plan_version + 1,
                                task_id=world.plans[r].task_id, base_duration_ticks=1)
    world.replace_plan_group(fresh)
    seen = len(sim.trace.events)
    sim.tick()
    assert sim.deadlock_controller.containment is None
    assert set(SCOPE) <= attempts(sim, seen)
