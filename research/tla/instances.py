"""Export finite model instances from the real repository code.

Every recovery path and cross-robot dependency in ``specs/Instances.tla`` comes
from the production solver adapter and ``compile_adg``; the ``Ref*`` instances
come from running the checked-in ``compact-four-robot`` scenario.  Nothing is
typed by hand except the small synthetic maps and outsider routes below.

    uv run --frozen python research/tla/instances.py            # rewrite
    uv run --frozen python research/tla/instances.py --check    # drift check
"""

from __future__ import annotations

import sys
from dataclasses import dataclass, field, replace
from pathlib import Path

import baseline  # noqa: F401  (first: selects the kernel)

from mapf_splice.adg import compile_adg
from mapf_splice.delay import DeterministicDelaySchedule
from mapf_splice.domain import Cell, Plan, Robot, Task, TaskStatus
from mapf_splice.mapf_pibt import solve
from mapf_splice.planning import compile_path
from mapf_splice.recovery import RecoveryState, ScopedMapfProblem
from mapf_splice.routing import find_path
from mapf_splice.scenario import WarehouseMap, load_scenario
from mapf_splice.simulation import DeterministicSimulator

ROOT = Path(__file__).resolve().parents[2]
TARGET = Path(__file__).resolve().parent / "specs" / "Instances.tla"
FOUR = ROOT / "scenarios/compact-four-robot/scenario.json"
THREE = ROOT / "scenarios/compact-three-robot/scenario.json"

Rc = tuple[int, int]


@dataclass(frozen=True)
class Leg:
    path: tuple[Rc, ...]
    last: bool  # True when finishing the leg finishes the task


@dataclass(frozen=True)
class Instance:
    name: str
    note: str
    paths: dict[str, tuple[Rc, ...]]  # recovery paths, trailing waits trimmed
    deps: dict[str, tuple[tuple[tuple[str, int], ...], ...]]
    pos: dict[str, Rc]
    gen: dict[str, int]  # generation before the splice
    work: dict[str, tuple[Leg, ...]] = field(default_factory=dict)
    done: dict[str, int] = field(default_factory=dict)
    rem: dict[str, int] = field(default_factory=dict)
    held: dict[str, tuple[int, ...]] = field(default_factory=dict)
    has_plan: dict[str, bool] = field(default_factory=dict)
    inited: tuple[str, ...] = ()  # outsiders past their first K-window
    loop_from: int = 2


def rc(cell: Cell) -> Rc:
    return (cell.row, cell.col)


def plan_path(plan: Plan) -> tuple[Rc, ...]:
    if not plan.actions:
        return (rc(plan.phase_goal),)
    return (*(rc(a.start) for a in plan.actions), rc(plan.actions[-1].end))


def cross_deps(plan: Plan) -> tuple[tuple[tuple[str, int], ...], ...]:
    return tuple(
        tuple(
            (d.robot_id, d.action_index)
            for d in action.dependencies
            if d.robot_id != plan.robot_id
        )
        for action in plan.actions
    )


# --- small synthetic instances -------------------------------------------------

# Corridor (row 0) with a pocket at (1,2) and a spur at (1,4).
SMALL_MAP = WarehouseMap((".....", "##.#."))
SMALL_STARTS = {"R1": (0, 1), "R2": (0, 2)}
SMALL_GOALS = {"R1": (0, 4), "R2": (0, 0)}


def small_plans(versions: int = 3) -> dict[str, Plan]:
    ids = tuple(sorted(SMALL_STARTS))
    # The solver sees only the participants, exactly as build_recovery_proposal.
    solution = solve(
        ScopedMapfProblem(
            ids,
            {r: Cell(*SMALL_STARTS[r]) for r in ids},
            {r: Cell(*SMALL_GOALS[r]) for r in ids},
            SMALL_MAP,
            64,
            0,
        )
    )
    return compile_adg(
        solution.paths,
        plan_versions={r: versions for r in ids},
        task_ids={r: f"T-{r}" for r in ids},
    )


def small(name: str, note: str, start: Rc | None, legs: tuple[Leg, ...]) -> Instance:
    plans = small_plans()
    pos = dict(SMALL_STARTS)
    gen = {"R1": 2, "R2": 2}
    extra: dict = {}
    if start is not None:
        pos["R4"] = start
        gen["R4"] = 0
        extra = {
            "work": {"R4": (Leg((start,), True), *legs)},
            "done": {"R4": 0},
            "rem": {"R4": 0},
            "held": {"R4": ()},
            "has_plan": {"R4": False},
        }
    return Instance(
        name,
        note,
        {r: plan_path(p) for r, p in plans.items()},
        {r: cross_deps(p) for r, p in plans.items()},
        pos,
        gen,
        **extra,
    )


# --- reference instances from the real compact-four-robot run ------------------


def run_to_install(sim: DeterministicSimulator, limit: int = 100) -> None:
    for _ in range(limit):
        sim.tick()
        active = sim.deadlock_controller.containment
        if active is not None and active.recovery_state is RecoveryState.INSTALLED:
            return
    raise RuntimeError("recovery was not installed")


def no_delay() -> DeterministicDelaySchedule:
    return DeterministicDelaySchedule(0, 0.0, 0, 0)


def four_robot_simulator(horizon: int = 3) -> DeterministicSimulator:
    return DeterministicSimulator.from_scenario(
        load_scenario(FOUR), committed_horizon=horizon
    )


def task_legs(sim: DeterministicSimulator, start: Rc, pickup: str, drop: str):
    stations = load_scenario(FOUR).stations
    legs, here = [], Cell(*start)
    for goal, last in ((stations[pickup], False), (stations[drop], True)):
        route = find_path(here, goal, is_traversable=sim.is_traversable)
        legs.append(Leg(tuple(rc(c) for c in route.cells), last))
        here = goal
    return tuple(legs)


def snapshot(
    sim: DeterministicSimulator, name: str, note: str, extra: tuple[Leg, ...]
) -> Instance:
    """Project the first post-install checkpoint; gen is rewound by the splice."""
    world = sim.world
    installed = sim.deadlock_controller.containment.installed_plan_versions
    outsiders = [r for r in sorted(world.robots) if r not in installed]
    data: dict = {k: {} for k in ("work", "done", "rem", "held", "has_plan")}
    data["inited"] = tuple(
        r for r in outsiders
        if r in world.plans and world.reservations.plan_initialized(world.plans[r])
    )
    for r in outsiders:
        robot, plan = world.robots[r], world.plans.get(r)
        if plan is None:
            first = Leg((rc(robot.position),), True)
        else:
            status = world.tasks[plan.task_id].status
            first = Leg(plan_path(plan), status is TaskStatus.TO_DROPOFF)
        data["work"][r] = (first, *extra)
        data["done"][r] = (
            0 if plan is None else sum(a.status == "completed" for a in plan.actions)
        )
        data["rem"][r] = robot.remaining_ticks
        data["held"][r] = tuple(
            a.action_index
            for a in world.reservations.committed_actions(r, robot.plan_version)
        )
        data["has_plan"][r] = plan is not None
    return Instance(
        name,
        note,
        {r: plan_path(world.plans[r]) for r in sorted(installed)},
        {r: cross_deps(world.plans[r]) for r in sorted(installed)},
        {r: rc(robot.position) for r, robot in sorted(world.robots.items())},
        {
            r: robot.plan_version - (1 if r in installed else 0)
            for r, robot in sorted(world.robots.items())
        },
        **data,
    )


SPUR_PATH: tuple[Rc, ...] = ((13, 9), (12, 9), (11, 9), (12, 9), (13, 9))


def spur_simulator() -> DeterministicSimulator:
    """The fixture of test_external_nonparticipant_releases_frontier..."""
    scenario = load_scenario(THREE)
    rows = list(scenario.warehouse_map.rows)
    for index in (12, 13):
        row = list(rows[index])
        row[9] = "."
        rows[index] = "".join(row)
    scenario = replace(scenario, warehouse_map=WarehouseMap(tuple(rows)))
    sim = DeterministicSimulator.from_scenario(scenario, committed_horizon=3)
    run_to_install(sim)
    path = tuple(Cell(*c) for c in SPUR_PATH)
    task = Task("T-R4-BLOCK", path[0], path[-1], 0, TaskStatus.TO_DROPOFF, "R4")
    sim.world.robots["R4"] = Robot(
        "R4", path[0], active_task_id=task.id, payload_task_id=task.id, plan_version=2
    )
    sim.world.tasks[task.id] = task
    sim.world.plans["R4"] = compile_path(
        path, robot_id="R4", plan_version=2, task_id=task.id
    )
    sim.world.validate()
    return sim


def spur_instance() -> Instance:
    inst = snapshot(spur_simulator(), "Spur", "", ())
    # The fixture inserts R4 with a plan that has not been admitted yet, so it is
    # an idle robot that receives its (single-leg) task eagerly on the next tick.
    return replace(
        inst,
        note="Existing external-block-then-release pytest fixture.",
        work={"R4": (Leg((SPUR_PATH[0],), True), Leg(SPUR_PATH, True))},
        has_plan={"R4": False},
        inited=(),
        gen={**inst.gen, "R4": 1},
    )


# R4 leaves D6, then repeats pickup (13,16) -> drop-off (12,16).
SHUTTLE_LEGS = (
    Leg(((14, 16), (13, 16)), False),
    Leg(((13, 16), (12, 16)), True),
    Leg(((12, 16), (13, 16)), False),
)


def build() -> tuple[Instance, ...]:
    corridor = ((1, 4), (0, 4), (0, 3))
    result = [
        small("Pair", "Two participants, nobody else.", None, ()),
        small(
            "PairVisit",
            "R4 enters R1's goal from a spur and leaves again.",
            (1, 4),
            (Leg(((1, 4), (0, 4), (1, 4)), True),),
        ),
        small(
            "PairHeadOn",
            "R4 leaves the spur against R1 and wants the pocket R2 uses.",
            (1, 4),
            (Leg((*corridor, (0, 2), (1, 2)), True),),
        ),
        small(
            "PairParks",
            "R4 drives to (0,2), finishes there and stays: an idle blocker.",
            (1, 4),
            (Leg((*corridor, (0, 2)), True),),
        ),
        small(
            "PairShuttle",
            "R4 repeats pickup (1,4) -> drop-off (0,4); (0,4) is R1's goal.",
            (0, 4),
            (Leg(((0, 4), (1, 4)), False), Leg(((1, 4), (0, 4)), True)),
        ),
    ]
    sim = four_robot_simulator()
    run_to_install(sim)
    result.append(
        snapshot(sim, "Hero", "Checked-in run: R4 finishes T4, no new work.", ())
    )
    result.append(
        snapshot(
            sim,
            "HeroNextTask",
            "Workload seed 1: R4 is next assigned G0001 = P4 -> D1.",
            task_legs(sim, (14, 16), "P4", "D1"),
        )
    )
    result.append(
        replace(
            snapshot(
                sim,
                "HeroShuttle",
                "Synthetic backlog: (13,16) -> (12,16) forever; (12,16) is R1's goal.",
                SHUTTLE_LEGS,
            ),
            loop_from=3,
        )
    )
    result.append(spur_instance())
    return tuple(result)


# --- TLA+ rendering --------------------------------------------------------------


def tla(value) -> str:
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, str):
        return f'"{value}"'
    if isinstance(value, Leg):
        return f"[path |-> {tla(value.path)}, last |-> {tla(value.last)}]"
    if isinstance(value, (tuple, list)):
        return "<<" + ", ".join(tla(v) for v in value) + ">>"
    if isinstance(value, frozenset):
        return "{" + ", ".join(tla(v) for v in sorted(value)) + "}"
    if isinstance(value, dict):
        if not value:
            return "[x \\in {} |-> 0]"
        pairs = (f"{tla(k)} :> {tla(v)}" for k, v in value.items())
        return "(" + " @@ ".join(pairs) + ")"
    raise TypeError(type(value))


def render(instances: tuple[Instance, ...]) -> str:
    lines = [
        "----------------------------- MODULE Instances -----------------------------",
        "(* GENERATED by research/tla/instances.py.  Do not edit.                   *)",
        "(* Paths and dependencies are output of the production solver + compiler.  *)",
        "EXTENDS Integers, Sequences, TLC",
    ]
    for i in instances:
        deps = {
            r: tuple(frozenset(group) for group in groups)
            for r, groups in i.deps.items()
        }
        held = {r: frozenset(v) for r, v in i.held.items()}
        lines += [
            "",
            f"\\* {i.name}: {i.note}",
            f"{i.name}_Order == {tla(tuple(sorted(i.pos)))}",
            f"{i.name}_Participants == {tla(frozenset(i.paths))}",
            f"{i.name}_RecPath == {tla(i.paths)}",
            f"{i.name}_RecDeps == {tla(deps)}",
            f"{i.name}_Work == {tla(i.work)}",
            f"{i.name}_Pos0 == {tla(i.pos)}",
            f"{i.name}_Gen0 == {tla(i.gen)}",
            f"{i.name}_Done0 == {tla(i.done)}",
            f"{i.name}_Rem0 == {tla(i.rem)}",
            f"{i.name}_Held0 == {tla(held)}",
            f"{i.name}_HasPlan0 == {tla(i.has_plan)}",
            f"{i.name}_Inited0 == {tla(frozenset(i.inited))}",
            f"{i.name}_LoopFrom == {tla({r: i.loop_from for r in i.work})}",
        ]
    lines.append("=" * 77)
    return "\n".join(lines) + "\n"


def main() -> int:
    text = render(build())
    if "--check" in sys.argv:
        same = TARGET.exists() and TARGET.read_text(encoding="utf-8") == text
        print("Instances.tla is", "up to date" if same else "STALE")
        return 0 if same else 1
    TARGET.write_text(text, encoding="utf-8")
    print(f"wrote {TARGET.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
