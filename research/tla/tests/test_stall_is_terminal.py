"""ADMISSION_STALLED is documented as terminal but lasts exactly one tick.

The stall itself is entered with the corrupted dependency of the existing test
``test_zero_authority_zero_grant_stalls_without_retry``.  No valid run in this
study reaches it, so this is a robustness finding, not a live failure.
"""

import pytest
from instances import (
    THREE,
    DeterministicSimulator,
    four_robot_simulator,
    load_scenario,
    run_to_install,
)

from mapf_splice.deadlock import DeadlockController
from mapf_splice.recovery import RecoveryState
from mapf_splice.trace import EventKind

SCOPE = {"R1", "R2", "R3"}


def three_robot_simulator() -> DeterministicSimulator:
    return DeterministicSimulator.from_scenario(
        load_scenario(THREE), committed_horizon=3
    )


def stall(sim: DeterministicSimulator) -> list:
    run_to_install(sim)
    plans = sim.world.plans
    plans["R3"].actions[0].dependencies = (plans["R1"].actions[-1].ref,)
    sim.tick()
    active = sim.deadlock_controller.containment
    assert active.recovery_state is RecoveryState.ADMISSION_STALLED
    seen = len(sim.trace.events)
    sim.tick()
    return sim.trace.events[seen:]


def normal_attempts(events) -> set[str]:
    return {
        e.robot_id for e in events
        if e.kind in (EventKind.ADMISSION_ACCEPTED, EventKind.ADMISSION_REJECTED)
    } & SCOPE


SIMULATORS = [three_robot_simulator, four_robot_simulator]


@pytest.mark.parametrize("make", SIMULATORS)
def test_current_behaviour_drops_the_stalled_incident(make) -> None:
    sim = make()
    events = stall(sim)
    assert EventKind.CONTAINMENT_INVALIDATED in {e.kind for e in events}
    assert sim.deadlock_controller.containment is None
    # The ADG plans of the failed recovery are now offered to normal admission.
    assert normal_attempts(events) == SCOPE


@pytest.mark.xfail(strict=True, reason="refresh() compares with pre-splice versions")
@pytest.mark.parametrize("make", SIMULATORS)
def test_stall_stays_terminal(make) -> None:
    """Regression test for the fix.  See the failure with ``--runxfail``."""
    sim = make()
    events = stall(sim)
    active = sim.deadlock_controller.containment
    assert active is not None
    assert active.recovery_state is RecoveryState.ADMISSION_STALLED
    assert normal_attempts(events) == set()


def installed_versions_hold(self, world) -> bool:
    return all(
        r in world.plans
        and world.plans[r].version == version == world.robots[r].plan_version
        for r, version in self.containment.installed_plan_versions.items()
    )


@pytest.mark.parametrize(
    ("patch_ownership", "attempts"), [(False, SCOPE), (True, set())]
)
def test_candidate_fix_needs_both_methods(
    monkeypatch, patch_ownership, attempts
) -> None:
    """refresh() alone keeps the incident but still leaks plans to _admit."""
    original = DeadlockController.refresh

    def refresh(self, world):
        active = self.containment
        if active is None or active.installed_plan_versions is None:
            return original(self, world)
        if installed_versions_hold(self, world):
            return None
        self._release()
        return active.scope_identity

    def owns(self, plan):
        active = self.containment
        return (
            active is not None
            and active.installed_plan_versions is not None
            and active.installed_plan_versions.get(plan.robot_id) == plan.version
        )

    monkeypatch.setattr(DeadlockController, "refresh", refresh)
    if patch_ownership:
        monkeypatch.setattr(DeadlockController, "is_executing_recovery_plan", owns)
    sim = three_robot_simulator()
    events = stall(sim)
    active = sim.deadlock_controller.containment
    assert active.recovery_state is RecoveryState.ADMISSION_STALLED
    assert normal_attempts(events) == attempts
