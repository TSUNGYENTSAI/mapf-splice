"""Finite instances of specs/Lifecycle.tla, solved by the real planner.

``Small`` is a tiny warehouse in which every robot owns one task.  The same object
builds a LifecycleSimulator and a TLC instance, so a behaviour of one can be
replayed on the other.

The oracle is the real ``kernel.plan_group``.  Which joint problems can come up is
not guessed: TLC reports every missing one, Python solves it, and the loop ends
when the full search asks for nothing new.
"""

from __future__ import annotations

import random
import re
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field, replace
from pathlib import Path
from types import SimpleNamespace

sys.path.append(str(Path(__file__).resolve().parents[1] / "tla"))

from kernel import (
    LIVE,
    POLICIES,
    LifecycleController,
    LifecycleSimulator,
    cross,
    plan_group,
    todo,
)
from run import CACHE, find_java

from mapf_splice.delay import DeterministicDelaySchedule
from mapf_splice.domain import ActionStatus, Cell, Robot, Task, TaskStatus
from mapf_splice.recovery import RecoveryIncidentRef
from mapf_splice.routing import RoutePath, find_path
from mapf_splice.scenario import WarehouseMap
from mapf_splice.traffic import CommittedReservationLedger
from mapf_splice.world import WorldState

SPECS = Path(__file__).resolve().parent / "specs"
Rc = tuple[int, int]


@dataclass(frozen=True)
class Small:
    name: str
    rows: tuple[str, ...]
    starts: dict[str, Rc]
    legs: dict[str, tuple[Rc, Rc]]  # pickup, drop-off
    loop: tuple[str, ...] = ()
    horizon: int = 2

    @property
    def map(self) -> WarehouseMap:
        return WarehouseMap(self.rows)

    @property
    def stations(self) -> frozenset[Cell]:
        return frozenset(Cell(*c) for legs in self.legs.values() for c in legs)

    def simulator(self, policy: str) -> LifecycleSimulator:
        world = WorldState(
            CommittedReservationLedger(self.horizon),
            robots={r: Robot(r, Cell(*c)) for r, c in self.starts.items()},
            tasks={
                f"T-{r}": Task(f"T-{r}", Cell(*a), Cell(*b), 0)
                for r, (a, b) in self.legs.items()
            },
        )
        for r in self.starts:
            world.assign_task(f"T-{r}", r)
        chosen = replace(POLICIES[policy], yield_idle=False)
        return LifecycleSimulator(
            world,
            self.map.is_traversable,
            DeterministicDelaySchedule(0, 0.0, 0, 0),
            deadlock_controller=LifecycleController(2, policy=chosen),
            warehouse_map=self.map,
            policy=chosen,
            station_cells=self.stations,
        )

    def solve(self, key: frozenset[tuple[str, Rc, Rc]]):
        """The oracle entry of one joint problem: the real planner, in isolation."""
        ids = tuple(sorted(r for r, _, _ in key))
        at = {r: (Cell(*a), Cell(*g)) for r, a, g in key}
        world = SimpleNamespace(
            robots={
                r: SimpleNamespace(position=at[r][0], active_task_id=r, plan_version=1)
                for r in ids
            },
            tasks={
                r: Task(r, at[r][1], at[r][1], 0, TaskStatus.TO_PICKUP, r) for r in ids
            },
            plans={},
        )
        identity = tuple((r, 1) for r in ids)
        ref = RecoveryIncidentRef(identity, identity, 0)
        found, _ = plan_group(world, ref, [self.map], "pibt", 128)
        if found is None:
            raise RuntimeError(f"planner has no solution for {sorted(key)}")
        paths = {
            r: tuple(
                (c.row, c.col)
                for c in found.solution.paths[r][: len(found.plans[r].actions) + 1]
            )
            for r in ids
        }
        deps = {
            r: tuple(
                frozenset(
                    (d.robot_id, len(found.plans[d.robot_id].actions) - d.action_index)
                    for d in a.dependencies
                    if d.robot_id != r
                )
                for a in found.plans[r].actions
            )
            for r in ids
        }
        return {
            "path": paths,
            "deps": deps,
            "waits": {r: found.waits_for.get(r, "") for r in ids},
        }


TINY = {
    "ring": (".....", ".#.#.", "....."),
    "spur": ("##.##", ".....", ".#.#.", "....."),
}


def random_small(seed: int) -> Small:
    """Three robots, one task each, on one of two tiny maps."""
    rng = random.Random(seed)
    rows = TINY[rng.choice(list(TINY))]
    cells = [
        (r, c) for r, row in enumerate(rows) for c, x in enumerate(row) if x != "#"
    ]
    ids = ["R1", "R2", "R3"]
    starts, pickups, dropoffs = (rng.sample(cells, 3) for _ in range(3))
    return Small(
        f"small-{seed}",
        rows,
        dict(zip(ids, starts, strict=True)),
        {r: (p, d) for r, p, d in zip(ids, pickups, dropoffs, strict=True)},
    )


# --- TLA+ text


def tla(value) -> str:
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, str):
        return f'"{value}"'
    if isinstance(value, tuple):
        return "<<" + ", ".join(map(tla, value)) + ">>"
    if isinstance(value, frozenset):
        return "{" + ", ".join(sorted(map(tla, value))) + "}"
    if isinstance(value, dict):
        if value and all(isinstance(k, str) and k.isidentifier() for k in value):
            return "[" + ", ".join(f"{k} |-> {tla(v)}" for k, v in value.items()) + "]"
        if not value:
            return "[x \\in {} |-> 0]"
        items = [f"({tla(k)} :> {tla(v)})" for k, v in value.items()]
        while len(items) > 1:  # balanced, because @@ copies both sides
            items = [" @@ ".join(items[i : i + 2]) for i in range(0, len(items), 2)]
            items = [f"({x})" for x in items]
        return items[0]
    raise TypeError(type(value))


def routes(small: Small) -> dict:
    ground = small.map
    cells = [
        Cell(r, c)
        for r in range(ground.height)
        for c in range(ground.width)
        if ground.is_traversable(Cell(r, c))
    ]
    table = {}
    for start in cells:
        for goal in cells:
            found = find_path(start, goal, is_traversable=ground.is_traversable)
            if isinstance(found, RoutePath):
                table[((start.row, start.col), (goal.row, goal.col))] = tuple(
                    (c.row, c.col) for c in found.cells
                )
    return table


MISS = re.compile(r'<<"MISS",(\{.*?\})>>(?=[^>,}])')
TRIPLE = re.compile(r'<<"(\w+)",<<(\d+),(\d+)>>,<<(\d+),(\d+)>>>>')


def missing_keys(output: str) -> set[frozenset]:
    """Joint problems TLC asked for; its pretty printer breaks lines at will."""
    if '"MISS"' not in output:
        return set()
    flat = re.sub(r"\s+", "", output)
    keys = {
        frozenset(
            (r, (int(a), int(b)), (int(c), int(d)))
            for r, a, b, c, d in TRIPLE.findall(found)
        )
        for found in MISS.findall(flat)
    }
    if not keys or frozenset() in keys:
        raise RuntimeError("cannot parse the oracle request of TLC")
    return keys


@dataclass(frozen=True)
class Check:
    """One TLC run with its declared outcome ("" = complete and no violation)."""

    id: str
    small: Small
    handoff: str
    properties: tuple[str, ...]
    expect: str = ""
    temporal: bool = False
    any_scope: bool = False
    yields: bool = True
    eager: bool = True
    durations: tuple[int, ...] = (1,)
    mutations: tuple[str, ...] = ()
    question: str = ""

    def config(self) -> str:
        lines = [
            f"SPECIFICATION {'FairSpec' if self.temporal else 'Spec'}",
            "CONSTANTS",
        ]
        lines += [
            f"  {k} <- I_{k}"
            for k in (
                "Order",
                "Start",
                "Legs",
                "Loop",
                "Route",
                "Oracle",
                "Durations",
                "Mut",
            )
        ]
        lines += [
            f"  K = {self.small.horizon}",
            f"  Eager = {tla(self.eager)}",
            f'  Handoff = "{self.handoff}"',
            f"  AnyScope = {tla(self.any_scope)}",
            f"  Yield = {tla(self.yields)}",
        ]
        for p in self.properties:
            action = p in ("OutsidersUntouched", "StuckIsExplained")
            kind = "PROPERTY" if self.temporal or action else "INVARIANT"
            lines.append(f"{kind} {p}")
        return "\n".join([*lines, "CHECK_DEADLOCK FALSE"]) + "\n"


@dataclass
class Outcome:
    violated: str | None
    complete: bool
    distinct: int = 0
    depth: int = 0
    rounds: int = 0
    seconds: float = 0.0
    oracle: dict = field(default_factory=dict)
    output: str = ""


def tlc(
    check: Check,
    oracle: dict,
    *,
    probe: bool,
    workers: int = 2,
    timeout: int = 100,
    trace: Path | None = None,
    replay: list | None = None,
) -> str:
    """Run TLC once and return its output; probing checks no property at all.

    ``replay`` is a list of projected Python states: TLC then only follows them and
    reports a deadlock where the model does not allow the next one.
    """
    small = check.small
    java, jar = find_java(), CACHE / "tla2tools.jar"
    if java is None or not jar.exists():
        raise RuntimeError("TLA+ tools missing: run `research/tla/run.py setup`")
    values = {
        "Order": tuple(sorted(small.starts)),
        "Start": small.starts,
        "Legs": small.legs,
        "Loop": frozenset(small.loop),
        "Route": routes(small),
        "Oracle": oracle,
        "Durations": frozenset(check.durations),
        "Mut": frozenset(check.mutations),
    }
    text = ["---- MODULE MC ----", "EXTENDS Lifecycle"]
    text += [f"I_{k} == {tla(v)}" for k, v in values.items()]
    config = check.config()
    if replay is not None:
        text += [
            "VARIABLE i",
            f"T == {tla(tuple(replay))}",
            "TInit == Init /\\ i = 1 /\\ s = T[1]",
            "TNext == \\/ i < Len(T) /\\ Next /\\ s' = T[i + 1] /\\ i' = i + 1",
            "         \\/ i = Len(T) /\\ UNCHANGED <<s, orphan, miss, i>>",
            "TSpec == TInit /\\ [][TNext]_<<s, orphan, miss, i>>",
        ]
        config = config.replace("SPECIFICATION Spec", "SPECIFICATION TSpec").replace(
            "CHECK_DEADLOCK FALSE", "CHECK_DEADLOCK TRUE"
        )
    text += ["===="]
    if probe:
        config = (
            "\n".join(
                line
                for line in config.replace("FairSpec", "Spec").splitlines()
                if not line.startswith(("INVARIANT", "PROPERTY"))
            )
            + "\n"
        )
    (CACHE / "tmp").mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(dir=CACHE / "tmp"))
    try:
        shutil.copy(SPECS / "Lifecycle.tla", work)
        (work / "MC.tla").write_text("\n".join(text), encoding="utf-8")
        (work / "MC.cfg").write_text(config, encoding="utf-8")
        command = [
            java,
            "-Xmx3g",
            "-XX:+UseParallelGC",
            "-XX:ParallelGCThreads=2",
            "-cp",
            str(jar),
            "tlc2.TLC",
            "-workers",
            str(workers),
            "-noGenerateSpecTE",
            "-metadir",
            str(work / "states"),
            "-fp",
            "0",
            "-seed",
            "0",
        ]
        if trace is not None:
            command += ["-dumpTrace", "json", str(trace)]
        done = subprocess.run(
            [*command, "MC"], cwd=work, capture_output=True, text=True, timeout=timeout
        )
    finally:
        shutil.rmtree(work, ignore_errors=True)
    return done.stdout + done.stderr


STATS = re.compile(r"([\d,]+) distinct states found, ([\d,]+) states left on queue")
VIOLATED = re.compile(
    r"(?:Invariant|(?:Action |Temporal )?[Pp]roperty) (\S+) (?:is|was) violated"
)


def explore(check: Check, oracle: dict | None = None, **options) -> Outcome:
    """Close the oracle under reachability while checking the declared properties.

    A safety violation is final even if other branches still miss an oracle entry.
    A temporal verdict needs the closed oracle, so such runs probe first.
    """
    began = time.monotonic()
    table = {} if oracle is None else oracle  # shared between checks of one instance
    probe = check.temporal
    for rounds in range(1, 40):
        text = tlc(check, table, probe=probe, **options)
        found = VIOLATED.search(text)
        violated = found.group(1) if found else None
        if violated is None and "Temporal properties were violated" in text:
            violated = check.properties[0]
        complete = "Model checking completed. No error has been found." in text
        if not complete and violated is None:
            raise RuntimeError(f"{check.id}: TLC did not decide\n{text[-3000:]}")
        missing = set() if violated else missing_keys(text)
        if missing:
            if missing <= set(table):
                raise RuntimeError(f"{check.id}: TLC does not find solved oracle keys")
            table |= {k: check.small.solve(k) for k in sorted(missing, key=repr)}
        elif probe:
            probe = False
        else:
            break
    else:
        raise RuntimeError(f"{check.id}: oracle did not close")
    distinct, queue = STATS.findall(text)[-1]
    if complete and queue != "0":
        raise RuntimeError(f"{check.id}: states left on queue")
    depth = re.findall(r"complete state graph search is (\d+)", text)
    return Outcome(
        violated,
        complete,
        int(distinct.replace(",", "")),
        int(depth[-1]) if depth else 0,
        rounds,
        round(time.monotonic() - began, 1),
        table,
        text,
    )


# --- Python -> model


def project(sim: LifecycleSimulator, small: Small) -> dict:
    """The model's view of a simulator between two ticks."""
    # v0.1 keeps satisfied dependencies in its plans; the model never lists them.
    raw = sim.policy.handoff == "goals"
    world, view = (
        sim.world,
        {k: {} for k in ("path", "deps", "h", "rem", "init", "leg", "goal", "staged")},
    )
    size = {r: len(p.actions) for r, p in world.plans.items()}
    legs = {"assigned": 0, "to-pickup": 1, "to-drop-off": 2, "completed": 3}
    for r in sorted(small.starts):
        robot, plan = world.robots[r], world.plans.get(r)
        rest = () if plan is None else todo(plan)
        at = lambda c: (c.row, c.col)  # noqa: E731
        view["path"][r] = (at(robot.position), *(at(a.end) for a in rest))
        view["deps"][r] = tuple(
            frozenset(
                (d.robot_id, size[d.robot_id] - d.action_index)
                for d in cross(a)
                if not (raw and world.action(d).status is ActionStatus.COMPLETED)
            )
            for a in rest
        )
        view["h"][r] = (
            0
            if plan is None
            else len(world.reservations.committed_actions(r, plan.version))
        )
        view["rem"][r] = robot.remaining_ticks
        view["init"][r] = plan is not None and world.reservations.plan_initialized(plan)
        leg = view["leg"][r] = legs[world.tasks[f"T-{r}"].status.value]
        view["goal"][r] = (
            small.starts[r] if leg == 0 else small.legs[r][min(leg, 2) - 1]
        )
        keeper, phase = sim._staged.get(r, ("", None))
        view["staged"][r] = keeper if keeper and sim._phases()[keeper] == phase else ""
    active = sim.deadlock_controller.containment
    if active is None:
        view["inc"] = {"st": "none", "scope": frozenset()}
    else:
        view["inc"] = {
            "st": "live" if active.recovery_state in LIVE else "drain",
            "scope": frozenset(r for r, _ in active.scope_identity),
        }
    return view


def python_trace(small: Small, policy: str = "F++", ticks: int = 120):
    """Projected states of a real run and the oracle entries of its installs."""
    sim = small.simulator(policy)
    states = [project(sim, small)]
    while sim.world.tick < ticks and states[-1]["leg"] != dict.fromkeys(
        small.starts, 3
    ):
        sim.tick()
        states.append(project(sim, small))
    oracle = {
        key: small.solve(key)
        for e in sim.log
        if e["event"] == "proposal"
        for key in [frozenset(e["problem"])]
    }
    return sim, states, oracle


def conforms(
    small: Small, policy: str = "F++", *, handoff: str = "install", change=None
) -> tuple[bool, int, int]:
    """(every step of the real run is a model step, steps, splices).

    ``change`` tampers with the list of states, to show that the check can fail.
    """
    sim, states, oracle = python_trace(small, policy)
    if change is not None:
        change(states)
    check = Check("replay", small, handoff, (), any_scope=True, yields=False)
    text = tlc(check, oracle, probe=True, replay=states)
    refused = "Error: Deadlock reached" in text
    if not refused and "No error has been found" not in text:
        raise RuntimeError(text[-2500:])
    return (not refused, len(states) - 1, sum(e["event"] == "install" for e in sim.log))
