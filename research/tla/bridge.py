"""Two-way bridge between the real simulator and SharedTraffic.tla.

* ``record_run`` projects a real run onto the model variables at the simulator's
  own FrameRecorder checkpoints.
* ``check_trace`` asks TLC whether those consecutive states are model steps.
* ``replay_counterexample`` drives the real simulator with the task-release tick
  and action durations found in a TLC trace and compares every aligned state.

Production code is only called, never patched.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from instances import (
    Instance,
    Leg,
    cross_deps,
    four_robot_simulator,
    plan_path,
    rc,
    tla,
)
from run import CACHE, SPECS, find_java

from mapf_splice.domain import ActionRef, ActionStatus, Cell, Task, VertexResource
from mapf_splice.recovery import RecoveryState
from mapf_splice.simulation import DeterministicSimulator
from mapf_splice.trace import EventKind

# checkpoint -> model pc of the state that this checkpoint shows
CHECKPOINT_PC = {
    "after-release": "tasks",
    "after-task-advance": "admitN",
    "after-admission": "start",
    "after-action-start": "install",
    "after-recovery-install": "complete",
}
RSTATE = {
    RecoveryState.PROPOSAL_READY: "READY",
    RecoveryState.INSTALLED: "INSTALLED",
    RecoveryState.EXECUTING: "EXECUTING",
    RecoveryState.COMPLETED: "COMPLETED",
    RecoveryState.ADMISSION_STALLED: "STALLED",
}


def resource_key(resource) -> tuple:
    if isinstance(resource, VertexResource):
        return ("v", rc(resource.cell))
    return ("e", frozenset({rc(resource.first), rc(resource.second)}))


@dataclass
class ProjectionRecorder:
    """Duck-typed replacement for FrameRecorder; strictly read-only."""

    incident: int = 1  # 1 = first installed recovery of the run
    states: list[dict] = field(default_factory=list)
    ticks: list[int] = field(default_factory=list)
    participants: tuple[str, ...] = ()
    legs: dict[str, list[tuple[int, Leg]]] = field(default_factory=dict)
    first: dict = field(default_factory=dict)
    finished: bool = False

    def record(self, *, checkpoint, world, controller, trace, **_ignored) -> None:
        if self.finished:
            return
        active = controller.containment
        rstate = RSTATE.get(active.recovery_state) if active is not None else None
        if not self.states:
            if checkpoint != "after-confirmation" or rstate != "READY":
                return
            self.incident -= 1
            if self.incident:
                return
            self.participants = tuple(r for r, _ in active.scope_identity)
            self._capture(world, "READY", "install")
            return
        if checkpoint == "after-recovery-completion":
            return
        if any(e.kind is EventKind.RECOVERY_COMPLETED and e.tick == world.tick
               for e in trace.events[-200:]):
            rstate = "COMPLETED"
        elif rstate is None:
            rstate = "RELEASED"
        pc = CHECKPOINT_PC.get(checkpoint)
        if pc is None:
            return
        self._capture(world, rstate, pc)
        self.finished = rstate == "COMPLETED"

    def _capture(self, world, rstate: str, pc: str) -> None:
        old_plan = rstate == "READY"
        pos, gen, leg, has, done, rem, inited = {}, {}, {}, {}, {}, {}, set()
        for r, robot in sorted(world.robots.items()):
            plan = world.plans.get(r)
            mask = old_plan and r in self.participants  # model ignores old plans
            pos[r], gen[r] = rc(robot.position), robot.plan_version
            has[r] = plan is not None
            rem[r] = robot.remaining_ticks
            done[r] = 0 if plan is None or mask else sum(
                a.status is ActionStatus.COMPLETED for a in plan.actions
            )
            if plan is not None and not mask:
                if world.reservations.plan_initialized(plan):
                    inited.add(r)
            if r not in self.participants:
                seen = self.legs.setdefault(r, [])
                if not seen:
                    here = Leg((pos[r],), True) if plan is None else self._leg(
                        world, plan)
                    seen.append((gen[r], here))
                elif gen[r] != seen[-1][0]:
                    seen.append((gen[r], self._leg(world, plan)))
                leg[r] = len(seen)
        ledger = {
            (resource_key(resource), owner.robot_id, owner.plan_version,
             owner.action_index)
            for resource, owners in world.reservations.reservation_snapshot()
            for owner in owners
        }
        if not self.states:
            self.first = {
                "pos": pos, "gen": gen, "done": done, "rem": rem, "has": has,
                "held": {
                    r: tuple(a.action_index for a in
                             world.reservations.committed_actions(r, gen[r]))
                    for r in leg
                },
            }
        self.states.append({
            "pos": pos, "gen": gen, "leg": leg, "has": has, "done": done,
            "rem": rem, "ledger": ledger, "inited": inited, "rstate": rstate,
            "pc": pc,
        })
        self.ticks.append(world.tick)

    @staticmethod
    def _leg(world, plan) -> Leg:
        return Leg(plan_path(plan), world.tasks[plan.task_id].status != "to-pickup")


def record_run(
    sim: DeterministicSimulator,
    ticks: int,
    incident: int = 1,
) -> tuple[Instance, list[dict], list[int]]:
    """Run at most ``ticks`` ticks and return (instance, states, tick numbers)."""
    recorder = ProjectionRecorder(incident=incident)
    sim.recorder = recorder
    specs = None
    for _ in range(ticks):
        sim.tick()
        if specs is None and recorder.states:
            specs = {r: sim.world.plans[r] for r in recorder.participants}
        if recorder.finished:
            break
    if specs is None:
        raise RuntimeError("no recovery was installed in this run")
    first = recorder.first
    outsiders = sorted(recorder.legs)
    instance = Instance(
        "T", "recorded Python run",
        {r: plan_path(p) for r, p in specs.items()},
        {r: cross_deps(p) for r, p in specs.items()},
        first["pos"], first["gen"],
        {r: tuple(leg for _, leg in recorder.legs[r]) for r in outsiders},
        {r: first["done"][r] for r in outsiders},
        {r: first["rem"][r] for r in outsiders},
        {r: first["held"][r] for r in outsiders},
        {r: first["has"][r] for r in outsiders},
        tuple(r for r in outsiders if r in recorder.states[0]["inited"]),
    )
    return instance, recorder.states, recorder.ticks


# --- Python trace -> TLC -----------------------------------------------------------


def _state(state: dict) -> str:
    def resource(key: tuple) -> str:
        kind, value = key
        return tla((kind, value))

    ledger = "{" + ", ".join(
        f"<<{resource(k)}, {tla(r)}, {g}, {i}>>"
        for k, r, g, i in sorted(state["ledger"], key=repr)
    ) + "}"
    parts = [f"{k} |-> {tla(state[k])}" for k in
             ("pos", "gen", "leg", "has", "done", "rem", "rstate", "pc")]
    parts += [f"ledger |-> {ledger}", f"inited |-> {tla(frozenset(state['inited']))}"]
    return "[" + ", ".join(parts) + "]"


@dataclass(frozen=True)
class TraceVerdict:
    accepted: bool
    records: int
    matched: int  # records reproduced before TLC ran out of model steps
    output: str


def check_trace(instance: Instance, states: list[dict], horizon: int) -> TraceVerdict:
    """TLC decides; anything but a clean accept/reject raises."""
    java = find_java()
    if java is None or not (CACHE / "tla2tools.jar").exists():
        raise RuntimeError("TLA+ tools missing: run `run.py setup`")
    deps = {r: tuple(frozenset(g) for g in groups) for r, groups in
            instance.deps.items()}
    values = {
        "Order": tuple(sorted(instance.pos)),
        "Participants": frozenset(instance.paths), "RecPath": instance.paths,
        "RecDeps": deps, "Work": instance.work, "Pos0": instance.pos,
        "Gen0": instance.gen, "Done0": instance.done, "Rem0": instance.rem,
        "Held0": {r: frozenset(v) for r, v in instance.held.items()},
        "HasPlan0": instance.has_plan, "Inited0": frozenset(instance.inited),
        "LoopFrom": {r: 2 for r in instance.work},
    }
    lines = ["---- MODULE TraceData ----", "EXTENDS Integers, Sequences, TLC"]
    lines += [f"T_{k} == {tla(v)}" for k, v in values.items()]
    lines += [
        "T_Durations == [r \\in {" + ", ".join(tla(r) for r in sorted(instance.pos))
        + "} |-> 1..4]",
        "Trace == <<" + ",\n".join(_state(s) for s in states) + ">>",
        "====",
    ]
    cfg = ["SPECIFICATION TraceSpec", "CONSTANTS"]
    cfg += [f"  {k} <- T_{k}" for k in (*values, "Durations")]
    cfg += [f"  K = {horizon}", '  Release = "any"', "  Recurrent = FALSE",
            "  StaleEvents = FALSE", "  RecoveryFirst = FALSE", "  Mut = {}",
            "INVARIANT NotAccepted", "CHECK_DEADLOCK FALSE"]
    (CACHE / "tmp").mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(dir=CACHE / "tmp"))
    try:
        for name in ("SpliceContract", "SharedTraffic", "TraceSharedTraffic"):
            shutil.copy(SPECS / f"{name}.tla", work)
        (work / "TraceData.tla").write_text("\n".join(lines), encoding="utf-8")
        (work / "Trace.cfg").write_text("\n".join(cfg) + "\n", encoding="utf-8")
        done = subprocess.run(
            [java, "-Xmx1g", "-XX:+UseSerialGC",
             f"-Djava.io.tmpdir={CACHE / 'tmp'}", "-cp",
             str(CACHE / "tla2tools.jar"), "tlc2.TLC", "-workers", "1",
             "-noGenerateSpecTE", "-metadir", str(work / "states"),
             "-config", "Trace.cfg", "TraceSharedTraffic"],
            cwd=work, capture_output=True, text=True, timeout=120,
        )
    finally:
        shutil.rmtree(work, ignore_errors=True)
    text = done.stdout + done.stderr
    if "Invariant NotAccepted is violated" in text and done.returncode == 12:
        return TraceVerdict(True, len(states), len(states), text)
    if "Model checking completed. No error has been found." in text:
        depth = int(re.findall(r"graph search is (\d+)", text)[-1])
        # one hidden admitR state per tick: convert search depth to records
        visible = sum(1 for i in range(depth) if i % 6 != 4)
        return TraceVerdict(False, len(states), visible, text)
    raise RuntimeError(f"TLC did not decide (exit {done.returncode}):\n{text[-3000:]}")


# --- TLC counterexample -> Python ---------------------------------------------------


def load_counterexample(path: Path) -> tuple[list[dict], int | None]:
    """States of a results/traces file and the index the lasso returns to."""
    data = json.loads(path.read_text(encoding="utf-8"))
    source, _name, target = data["action"][-1]
    return data["state"], (target - 1 if target <= source else None)


def normalise(state: dict) -> dict:
    """Bring a TLC JSON state into the shape used by ProjectionRecorder."""
    def cell(value) -> tuple:
        return tuple(value)

    ledger = set()
    for (kind, value), r, g, i in state["ledger"]:
        key = cell(value) if kind == "v" else frozenset(cell(c) for c in value)
        ledger.add(((kind, key), r, g, i))
    out = {k: dict(state[k]) if state[k] else {} for k in
           ("gen", "leg", "has", "done", "rem")}
    out["pos"] = {r: cell(c) for r, c in state["pos"].items()}
    out |= {"ledger": ledger, "inited": set(state["inited"]),
            "rstate": state["rstate"], "pc": state["pc"]}
    return out


@dataclass
class ScheduledDelay:
    """DeterministicDelaySchedule look-alike with an explicit table."""

    extra: dict[tuple[str, int, int], int]

    def extra_ticks(self, ref: ActionRef) -> int:
        return self.extra.get((ref.robot_id, ref.plan_version, ref.action_index), 0)


@dataclass
class Replay:
    sim: DeterministicSimulator
    model: list[dict]
    python: list[dict]
    ticks: list[int]
    release_tick: int
    cycle_start: int | None  # index into ``model`` when the trace is a lasso

    def mismatches(self) -> list[tuple[int, str]]:
        found = []
        for index, (want, got) in enumerate(zip(self.model, self.python, strict=True)):
            found += [(index, key) for key in want if want[key] != got[key]]
        return found


def fold(state: dict, robot: str, first_gen: int, loop_from: int) -> dict:
    """Map a repeating outsider onto the two labels used when Recurrent = TRUE."""
    def g(r: str, value: int) -> int:
        return first_gen + (value - first_gen) % 2 if r == robot else value

    period = 2
    leg = {
        r: n if n < loop_from else loop_from + (n - loop_from) % period
        for r, n in state["leg"].items()
    }
    return state | {
        "leg": leg,
        "gen": {r: g(r, v) for r, v in state["gen"].items()},
        "ledger": {(k, r, g(r, v), i) for k, r, v, i in state["ledger"]},
    }


INSTALL_TICK = 18  # compact-four-robot, K = 3; asserted by the tests


def replay_counterexample(
    path: Path,
    stops: tuple[tuple[int, int], tuple[int, int]],
    *,
    backlog: int = 1,
    loop_from: int | None = None,
) -> Replay:
    """Replay a four-robot counterexample on the unmodified simulator.

    ``stops`` is the pickup and drop-off cell of R4's following task(s).  Only two
    things are taken from the trace: when the next task becomes available and how
    long each action takes.  Everything else must come out of the real code.
    """
    raw, cycle = load_counterexample(path)
    states = [normalise(s) for s in raw]
    tick, release, extra = INSTALL_TICK, None, {}
    for before, after in zip(states, states[1:], strict=False):
        if before["pc"] == "install":
            tick += 1
        if release is None and after["leg"]["R4"] == 2:
            release = tick
        for r, value in after["rem"].items():
            if before["pc"] == "start" and before["rem"][r] == 0 and value > 1:
                extra[(r, after["gen"][r], after["done"][r])] = value - 1
    if release is None:
        raise RuntimeError("the counterexample never gives R4 another task")
    if loop_from is not None and extra:
        raise RuntimeError("folded generations cannot carry a delay table")
    sim = four_robot_simulator()
    sim.delay_schedule = ScheduledDelay(extra)
    for number in range(1, backlog + 1):
        name = f"G{number:04d}"
        sim.world.tasks[name] = Task(name, Cell(*stops[0]), Cell(*stops[1]), release)
    visible = [i for i, s in enumerate(states) if s["pc"] != "admitR"]
    recorder = ProjectionRecorder()
    sim.recorder = recorder
    while len(recorder.states) < len(visible):
        sim.tick()
        if sim.world.tick > 400:
            raise RuntimeError("replay did not reach the counterexample length")
    python = recorder.states[: len(visible)]
    if loop_from is not None:
        python = [fold(s, "R4", states[0]["gen"]["R4"], loop_from) for s in python]
    return Replay(
        sim, [states[i] for i in visible], python, recorder.ticks[: len(visible)],
        release, None if cycle is None else sum(i < cycle for i in visible),
    )
