"""Question A on the real code: what the splice guards, and where.

Every world snapshot below is a value copy taken at a simulator checkpoint.
"""

from dataclasses import replace

import pytest
from instances import FOUR as SCENARIO
from instances import Cell, four_robot_simulator, load_scenario, run_to_install

from mapf_splice.deadlock import DeadlockController
from mapf_splice.domain import DomainError, TaskStatus
from mapf_splice.planning import compile_path
from mapf_splice.recovery import (
    RecoveryInstallFailure,
    RecoveryInstallFailureReason,
    RecoveryState,
    commit_recovery_splice,
)
from mapf_splice.simulation import DeterministicSimulator
from mapf_splice.trace import EventKind
from mapf_splice.workload import SeededTaskStream
from mapf_splice.world import WorldStateError

SCOPE = ("R1", "R2", "R3")


def facts(world) -> dict:
    """Everything SpliceContract.tla compares, plus tasks and reservations."""
    return {
        "robots": {r: replace(robot) for r, robot in sorted(world.robots.items())},
        "plans": {
            r: (p.version, p.task_id, tuple((a.ref, a.status) for a in p.actions))
            for r, p in sorted(world.plans.items())
        },
        "tasks": {t: replace(task) for t, task in sorted(world.tasks.items())},
        "ledger": world.reservations.reservation_snapshot(),
    }


class Checkpoints:
    """Duck-typed FrameRecorder that calls back with live objects."""

    def __init__(self, callback):
        self.callback = callback

    def record(self, *, checkpoint, world, controller, **_ignored):
        self.callback(checkpoint, world, controller)


def test_observers_see_either_no_or_all_new_generations() -> None:
    sim = four_robot_simulator()
    seen = []
    sim.recorder = Checkpoints(
        lambda name, world, _c: seen.append((world.tick, name, facts(world)))
    )
    run_to_install(sim)
    (tick, name, before), (same_tick, installed, after) = seen[-2:]
    assert (tick, name) == (18, "after-confirmation")
    assert (same_tick, installed) == (18, "after-recovery-install")
    for r in SCOPE:
        old, new = before["robots"][r], after["robots"][r]
        assert (old.plan_version, new.plan_version) == (2, 3)
        assert replace(new, plan_version=2) == old  # position, task, payload, idle
        assert after["plans"][r][0] == 3
    # The active outsider keeps its plan, running action and reservations.
    assert before["robots"]["R4"].active_action_ref is not None
    assert after["robots"]["R4"] == before["robots"]["R4"]
    assert after["plans"]["R4"] == before["plans"]["R4"]
    assert after["ledger"] == before["ledger"]
    assert after["tasks"] == before["tasks"]
    for _tick, _name, state in seen:
        generations = {state["plans"][r][0] for r in SCOPE if r in state["plans"]}
        assert not {2, 3} <= generations


def test_proposal_of_an_earlier_incident_is_rejected_in_a_real_run() -> None:
    """The old proposal is offered at the exact point where a new one is due."""
    scenario = load_scenario(SCENARIO)
    sim = DeterministicSimulator.from_scenario(scenario, committed_horizon=3)
    sim.task_stream = SeededTaskStream(scenario, 1043, 100, True)
    sim.task_stream.prepare_initial_tasks(sim.world)
    proposals, outcomes = [], []

    def offer_old(name, world, controller):
        active = controller.containment
        if name != "after-confirmation" or active is None:
            return
        if active.recovery_state is not RecoveryState.PROPOSAL_READY:
            return
        if proposals:
            before = facts(world)
            outcomes.append(
                commit_recovery_splice(world, controller, proposals[0], tick=world.tick)
            )
            assert facts(world) == before
            assert active.recovery_state is RecoveryState.PROPOSAL_READY
        proposals.append(active.recovery_proposal)

    sim.recorder = Checkpoints(offer_old)
    while len(outcomes) < 1 and sim.world.tick < 200:
        sim.tick()
    assert isinstance(outcomes[0], RecoveryInstallFailure)
    assert outcomes[0].reason is RecoveryInstallFailureReason.INCIDENT_MISMATCH
    installs = [
        e for e in sim.trace.events if e.kind is EventKind.RECOVERY_INSTALL_SUCCEEDED
    ]
    assert len(installs) == 2  # the current proposal was still installed


# --- two validation layers (robustness probes: containment prevents these states) ---


def at_proposal() -> tuple:
    """A real PROPOSAL_READY world, stopped just before the install phase."""
    captured = {}

    class Stop(Exception):
        pass

    def stop(name, world, controller):
        active = controller.containment
        if (
            name == "after-confirmation"
            and active is not None
            and active.recovery_state is RecoveryState.PROPOSAL_READY
        ):
            captured.update(world=world, controller=controller)
            raise Stop

    sim = four_robot_simulator()
    sim.recorder = Checkpoints(stop)
    with pytest.raises(Stop):
        for _ in range(100):
            sim.tick()
    world, controller = captured["world"], captured["controller"]
    return world, controller, controller.containment.recovery_proposal


def replan(world) -> None:
    old = world.plans["R3"]
    path = (*(a.start for a in old.actions), old.actions[-1].end)
    world.plans["R3"] = compile_path(
        path, robot_id="R3", plan_version=3, task_id=old.task_id
    )
    world.robots["R3"].plan_version = 3


def nudge(world) -> None:
    world.robots["R3"].position = Cell(12, 8)


def change_phase(world) -> None:
    task = world.tasks[world.robots["R3"].active_task_id]
    if task.status is TaskStatus.TO_PICKUP:
        task.status = TaskStatus.TO_DROPOFF
        world.robots["R3"].payload_task_id = task.id
    else:
        task.status = TaskStatus.TO_PICKUP
        world.robots["R3"].payload_task_id = None


@pytest.mark.parametrize(
    ("fault", "reason", "second_layer"),
    [
        (replan, RecoveryInstallFailureReason.STALE_PLAN_VERSION, True),
        (nudge, RecoveryInstallFailureReason.STALE_POSITION, True),
        (change_phase, RecoveryInstallFailureReason.TASK_OR_PHASE_CHANGED, False),
    ],
)
def test_stale_facts_and_the_second_layer(fault, reason, second_layer) -> None:
    """A-late-no-*: only the phase check has no backup in replace_plan_group."""
    world, controller, proposal = at_proposal()
    fault(world)
    before = facts(world)
    outcome = commit_recovery_splice(world, controller, proposal, tick=world.tick)
    assert isinstance(outcome, RecoveryInstallFailure)
    assert outcome.reason is reason
    assert facts(world) == before
    group = {r: spec.materialize() for r, spec in proposal.plans.items()}
    if second_layer:
        with pytest.raises(WorldStateError):
            world.replace_plan_group(group)
        assert facts(world) == before
    else:
        world.replace_plan_group(group)  # accepted: a plan to the old phase goal
        assert world.plans["R3"].version == 3


def test_interruption_between_publish_and_bookkeeping_is_a_probe(monkeypatch) -> None:
    """Injected exception: the world is new, the controller still says ready.

    Not reachable today: the state and generations that record_install_success
    checks were all checked by commit_recovery_splice in the same call.
    """
    world, controller, proposal = at_proposal()

    def fail(*_args, **_kwargs):
        raise DomainError("injected")

    monkeypatch.setattr(DeadlockController, "record_install_success", fail)
    with pytest.raises(DomainError, match="injected"):
        commit_recovery_splice(world, controller, proposal, tick=world.tick)
    assert {world.plans[r].version for r in SCOPE} == {3}
    assert controller.containment.recovery_state is RecoveryState.PROPOSAL_READY
    assert controller.containment.installed_plan_versions is None
