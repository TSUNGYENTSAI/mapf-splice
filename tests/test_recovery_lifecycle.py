"""An incident ends when its splice is published; the plans carry the ordering."""

from dataclasses import dataclass, replace
from pathlib import Path

import pytest

pytest.importorskip("numpy")

from mapf_splice.domain import (  # noqa: E402
    ActionStatus,
    Cell,
    Plan,
    Robot,
    Task,
    TaskStatus,
)
from mapf_splice.lifelong import (  # noqa: E402
    LifelongRunConfig,
    run_lifelong_validation,
)
from mapf_splice.orchestration import (  # noqa: E402
    MAX_INTERVENTIONS,
    EscalationReason,
    RecoveryOrchestrator,
)
from mapf_splice.planning import compile_path  # noqa: E402
from mapf_splice.preview import analyze_preview  # noqa: E402
from mapf_splice.scenario import load_scenario  # noqa: E402
from mapf_splice.simulation import DeterministicSimulator  # noqa: E402
from mapf_splice.trace import EventKind  # noqa: E402
from mapf_splice.traffic import CommittedReservationLedger  # noqa: E402
from mapf_splice.world import WorldState, WorldStateError  # noqa: E402

ROOT = Path(__file__).parents[1]
FOUR = load_scenario(ROOT / "scenarios/compact-four-robot/scenario.json")


@dataclass(frozen=True)
class LateTasks:
    """(release tick, pickup, delivery) on top of the scenario's own tasks."""

    tasks: tuple[tuple[int, str, str], ...]

    def release_due(self, world):
        for number, (tick, pickup, delivery) in enumerate(self.tasks, start=1):
            if tick == world.tick:
                task = Task(
                    f"L{number}", FOUR.stations[pickup], FOUR.stations[delivery], tick
                )
                world.tasks[task.id] = task
        return ()


def _simulator(*late: tuple[int, str, str], **options) -> DeterministicSimulator:
    sim = DeterministicSimulator.from_scenario(FOUR, committed_horizon=3, **options)
    sim.task_stream = LateTasks(late)
    return sim


def _tick(sim: DeterministicSimulator) -> None:
    sim.tick()
    sim.world.validate()
    assert len(sim.world.occupied_cells()) == len(sim.world.robots)
    # No incident outlives the tick in which it was confirmed.
    active = sim.deadlock_controller.containment
    assert active is None or active.confirmation_tick is None


def _all_done(sim: DeterministicSimulator, count: int) -> bool:
    tasks = sim.world.tasks.values()
    return len(tasks) >= count and all(
        task.status is TaskStatus.COMPLETED for task in tasks
    )


def _events(sim: DeterministicSimulator, kind: EventKind):
    return [event for event in sim.trace.events if event.kind is kind]


def _installs(sim: DeterministicSimulator) -> list[tuple[int, str]]:
    return [
        (event.tick, dict(event.details)["versions"])
        for event in _events(sim, EventKind.RECOVERY_INSTALL_SUCCEEDED)
    ]


def test_a_second_recovery_starts_before_the_first_goals_are_reached() -> None:
    # R4 is sent to P1 while R1-R3 carry out their splice and meets R1 head-on.
    # v0.1 kept the first incident open here and never moved R1 and R4 again.
    sim = _simulator((21, "P1", "D1"))
    while not _all_done(sim, 5):
        assert sim.world.tick < 100
        _tick(sim)
    assert _installs(sim) == [(18, "R1@3,R2@3,R3@3"), (29, "R1@4,R4@4")]
    first, second = _events(sim, EventKind.RECOVERY_COMPLETED)
    assert 29 < first.tick <= second.tick
    assert sim.world.tick == 60


def test_a_splice_must_not_orphan_actions_that_others_wait_for() -> None:
    sim = _simulator()
    while not _installs(sim):
        _tick(sim)
    world = sim.world
    waiting, awaited = min(world.obligations())
    plan = world.plans[awaited.robot_id]
    assert waiting != plan.robot_id
    before = (dict(world.plans), {r: x.plan_version for r, x in world.robots.items()})
    with pytest.raises(WorldStateError):
        world.replace_plan_group(
            {
                plan.robot_id: Plan(
                    plan.robot_id,
                    plan.version + 1,
                    plan.task_id,
                    world.robots[plan.robot_id].position,
                    (),
                )
            }
        )
    assert before == (
        world.plans,
        {r: x.plan_version for r, x in world.robots.items()},
    )


def test_obligations_are_met_one_by_one_and_leave_an_ordinary_plan() -> None:
    sim = _simulator()
    while not _installs(sim):
        _tick(sim)
    open_obligations = [len(sim.world.obligations())]
    while open_obligations[-1]:
        _tick(sim)
        open_obligations.append(len(sim.world.obligations()))
    assert open_obligations == sorted(open_obligations, reverse=True)
    assert open_obligations[0] == 10
    assert not any(plan.is_coordinated for plan in sim.world.plans.values())
    # From here on nobody asks for the coordinated profile any more.
    evaluated = len(_events(sim, EventKind.RECOVERY_ADMISSION_EVALUATED))
    while not _all_done(sim, 4):
        _tick(sim)
    assert len(_events(sim, EventKind.RECOVERY_ADMISSION_EVALUATED)) == evaluated


# -- a robot without work is in the way


def test_an_idle_robot_in_the_way_is_reported_and_not_moved() -> None:
    sim = _simulator((21, "P4", "D1"))
    assert sim.orchestrator.relocate_idle_robots is False
    assert RecoveryOrchestrator().relocate_idle_robots is False
    for _ in range(120):
        _tick(sim)
    escalated = [
        dict(event.details) for event in _events(sim, EventKind.RECOVERY_ESCALATED)
    ]
    assert escalated[-1]["reason"] == "blocked-by-occupancy"
    assert escalated[-1]["blockers"] == "R2@12:4"
    assert not any(task.relocates_idle_robot for task in sim.world.tasks.values())
    assert sim.world.robots["R2"].position == Cell(12, 4)
    # Said once per situation, not once per tick.
    assert len(escalated) == len({tuple(item.items()) for item in escalated})


def test_a_reported_block_dissolves_once_the_idle_robot_gets_work() -> None:
    later = ((50, "P3", "D6"), (50, "P2", "D3"), (50, "P1", "D2"))
    sim = _simulator((21, "P4", "D1"), *later)
    while not _all_done(sim, 8):
        assert sim.world.tick < 300
        _tick(sim)
    assert _events(sim, EventKind.RECOVERY_ESCALATED)
    assert not sim.orchestrator.escalations


def test_an_idle_robot_makes_room_if_the_operator_allows_it() -> None:
    sim = _simulator((21, "P4", "D1"), relocate_idle_robots=True)
    while not _all_done(sim, 5):
        assert sim.world.tick < 100
        _tick(sim)
    moved = [t for t in sim.world.tasks.values() if t.relocates_idle_robot]
    assert [task.assigned_robot_id for task in moved] == ["R2"]
    assert sim.world.robots["R2"].position not in set(FOUR.stations.values())


@pytest.mark.parametrize("seed", [1000, 1001, 1022])
def test_random_workloads_that_stopped_v0_1_are_finished(seed: int) -> None:
    config = LifelongRunConfig.from_json(
        ROOT / "validation/lifelong/random-k3-four-recoveries-seed1043.json"
    )
    summary = run_lifelong_validation(
        replace(config, workload_seed=seed, relocate_idle_robots=True)
    ).summary
    assert summary["termination_reason"] == "completed-and-drained"
    assert summary["tasks_completed"] == summary["tasks_released"]
    assert summary["invariant_violation_count"] == 0


# -- units


def _world(paths: dict[str, tuple[Cell, ...]], horizon: int = 3) -> WorldState:
    robots, tasks, plans = {}, {}, {}
    for robot_id, path in paths.items():
        task = Task(
            f"T-{robot_id}", path[-1], path[-1], 0, TaskStatus.TO_PICKUP, robot_id
        )
        robots[robot_id] = Robot(
            robot_id, path[0], active_task_id=task.id, plan_version=1
        )
        tasks[task.id] = task
        plans[robot_id] = compile_path(
            path, robot_id=robot_id, plan_version=1, task_id=task.id
        )
    return WorldState(
        robots=robots,
        tasks=tasks,
        plans=plans,
        reservations=CommittedReservationLedger(horizon),
    )


def test_preview_sees_everything_the_first_window_needs() -> None:
    # Neither next step is taken, yet neither first window of three can be granted:
    # each one ends where the other robot stands.
    row = tuple(Cell(0, col) for col in range(4))
    world = _world({"R1": row, "R2": row[::-1]})
    edges = {
        (item.waiting_robot_id, item.blocking_robot_id)
        for item in analyze_preview(world).dependencies
    }
    assert edges == {("R1", "R2"), ("R2", "R1")}


def test_a_group_that_never_gets_anywhere_is_given_up_explicitly() -> None:
    world = _world(
        {"R1": (Cell(0, 0), Cell(0, 1)), "R2": (Cell(0, 1), Cell(0, 0))}
    )
    orchestrator = RecoveryOrchestrator()
    scope = ("R1", "R2")
    orchestrator._interventions = {"R1": MAX_INTERVENTIONS, "R2": MAX_INTERVENTIONS - 1}
    assert not orchestrator.is_refused(world, scope)
    orchestrator._interventions["R2"] += 1
    assert orchestrator.is_refused(world, scope)
    (escalation,) = orchestrator.take_new_escalations()
    assert escalation.reason is EscalationReason.NO_NET_PROGRESS

    before = orchestrator.task_phases(world)
    action = world.plans["R1"].actions[0]
    action.status = ActionStatus.COMPLETED
    world.tasks["T-R1"].status = TaskStatus.CARRYING
    orchestrator.note_progress(world, before)
    assert not orchestrator.is_refused(world, scope)
    assert not orchestrator.escalations
