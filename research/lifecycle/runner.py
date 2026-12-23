"""Run one seeded workload under one policy and say how it ended.

The verdict uses the simulator state only.  After the last task release and
without random delays the simulator is a deterministic function of its state, so
a repeated state is a proof of livelock, not a timeout.
"""

from __future__ import annotations

import os
import time
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, replace
from functools import cache
from pathlib import Path
from types import SimpleNamespace

import kernel
from adapter import EventSimulator, Plant
from kernel import (
    LIVE,
    POLICIES,
    YIELD_PREFIX,
    LifecycleSimulator,
    cross,
    obligations,
    orphans,
    todo,
    wait_edges,
)

from mapf_splice.confirm import cyclic_components
from mapf_splice.delay import DeterministicDelaySchedule
from mapf_splice.domain import ActionStatus, Task, TaskStatus, VertexResource
from mapf_splice.scenario import load_scenario
from mapf_splice.workload import GeneratedTask, SeededTaskStream

WORKERS = int(os.environ.get("LIFECYCLE_WORKERS", "12"))
ROOT = Path(__file__).resolve().parents[2]
FOUR = "scenarios/compact-four-robot/scenario.json"


@dataclass(frozen=True)
class Job:
    policy: str
    seed: int
    horizon: int = 3
    release_until: int = 40
    random_start: bool = False
    delay: float = 0.0
    latency: int = 0
    scenario: str = FOUR
    drain: int = 1200  # ticks allowed after the last release
    # One task list for every policy.  The generator holds tasks back while six are
    # pending, so with it a policy that finishes less is also asked for less.
    frozen: bool = True
    events: int | None = None  # seed of an adapter.Plant, None = tick countdown
    # (pickup, delivery) released at a tick, on top of the scenario's initial tasks
    extra: tuple[tuple[int, str, str], ...] | None = None


@dataclass(frozen=True)
class FrozenStream:
    tasks: tuple  # GeneratedTask, in release order
    stations: object

    def release_due(self, world):
        due = tuple(t for t in self.tasks if t.release_tick == world.tick)
        for t in due:
            world.tasks[t.id] = Task(
                t.id,
                self.stations[t.pickup_station_id],
                self.stations[t.delivery_station_id],
                world.tick,
            )
        return due


@cache
def task_list(scenario: str, seed: int, until: int, random_start: bool) -> tuple:
    """What the repository's generator releases if nothing is ever pending."""
    bundle = load_scenario(ROOT / scenario)
    stream = SeededTaskStream(bundle, seed, until, random_start)
    world = LifecycleSimulator.build(bundle, POLICIES["A"]).world
    stream.prepare_initial_tasks(world)
    for tick in range(until + 1):
        stream.release_due(SimpleNamespace(tick=tick, tasks={}, validate=lambda: None))
    return stream.released


def build(job: Job) -> LifecycleSimulator:
    scenario = load_scenario(ROOT / job.scenario)
    kind = LifecycleSimulator if job.events is None else EventSimulator
    policy = POLICIES[job.policy]
    if job.events is not None:
        policy = replace(policy, deadline=4)
    sim = kind.build(scenario, policy, horizon=job.horizon)
    sim.solver_latency = job.latency
    if job.extra is not None:
        sim.task_stream = FrozenStream(
            tuple(GeneratedTask(f"X{i}", *task) for i, task in enumerate(job.extra, 1)),
            scenario.stations,
        )
    else:
        sim.task_stream = SeededTaskStream(
            scenario, job.seed, job.release_until, job.random_start
        )
        sim.task_stream.prepare_initial_tasks(sim.world)
        if job.frozen:
            sim.task_stream = FrozenStream(
                task_list(job.scenario, job.seed, job.release_until, job.random_start),
                scenario.stations,
            )
    sim.delay_schedule = DeterministicDelaySchedule(job.seed, job.delay, 1, 3)
    if job.events is not None:
        sim.attach(Plant(job.events))
    return sim


class UnsafeState(AssertionError):
    pass


def check_safety(sim: LifecycleSimulator) -> None:
    """Independent of the ledger where possible; raises on the first violation."""
    world = sim.world
    running = {
        r: world.action(x.active_action_ref)
        for r, x in world.robots.items()
        if x.active_action_ref is not None
    }
    for r, action in running.items():
        for q, other in world.robots.items():
            if q == r:
                continue
            if action.end == other.position:
                raise UnsafeState(f"{r} drives into {q}")
            move = running.get(q)
            if move is not None and move.end == action.end:
                raise UnsafeState(f"{r} and {q} share a target")
    for resource, owners in world.reservations.reservation_snapshot():
        if len({(o.robot_id, o.plan_version) for o in owners}) > 1:
            raise UnsafeState(f"double owner of {resource}")
        if isinstance(resource, VertexResource):
            body = world.occupied_cells().get(resource.cell)
            if body is not None and body not in {o.robot_id for o in owners}:
                raise UnsafeState(f"{resource} granted under {body}")
    if sim.policy.handoff != "goals" and orphans(world):
        raise UnsafeState(f"orphaned obligation {sorted(orphans(world))[0]}")


def fingerprint(sim: LifecycleSimulator) -> tuple:
    """Everything the next tick depends on, with plan versions abstracted away."""
    world, active = sim.world, sim.deadlock_controller.containment
    rel = {r: p.version for r, p in world.plans.items()}
    return (
        tuple(
            (
                r,
                x.position,
                x.active_task_id
                if x.active_task_id is None
                or not x.active_task_id.startswith(YIELD_PREFIX)
                else YIELD_PREFIX,
                x.remaining_ticks,
            )
            for r, x in sorted(world.robots.items())
        ),
        tuple(
            (
                r,
                world.reservations.plan_initialized(p),
                tuple(
                    (
                        a.start,
                        a.end,
                        a.status,
                        tuple(
                            (
                                d.robot_id,
                                d.action_index - len(world.plans[d.robot_id].actions)
                                if d.plan_version == rel.get(d.robot_id)
                                else None,
                            )
                            for d in cross(a)
                        ),
                    )
                    for a in todo(p)
                ),
                len(world.reservations.committed_actions(r, p.version)),
            )
            for r, p in sorted(world.plans.items())
        ),
        tuple(
            (t.id, t.status)
            for t in sorted(world.tasks.values(), key=lambda t: t.id)
            if t.status is not TaskStatus.COMPLETED
            and not t.id.startswith(YIELD_PREFIX)
        ),
        None
        if active is None
        else (
            active.state,
            active.recovery_state,
            tuple(r for r, _ in active.scope_identity),
        ),
        tuple(
            sorted(
                (tuple(r for r, _ in g.scope_identity), n)
                for g, n in sim.deadlock_controller._counts.items()
            )
        ),
        tuple(sorted(sim._idle_wait.items())),
        tuple(
            sorted((r, k, sim._phases()[k] == v) for r, (k, v) in sim._staged.items())
        ),
        tuple(sorted(sim.interventions.items())),
        tuple(sorted(m[0] - world.tick for m in sim._mailbox)),
        tuple(
            sorted(
                s
                for s, given in sim._refused.items()
                if all(
                    r in world.plans for r in s
                )  # otherwise it has no goal to compare
                and given == sim._inputs(s)
            )
        ),
    )


def shape(sim: LifecycleSimulator) -> str:
    """Why does nothing move?  Terminal wait chains end in a cycle or in a robot
    that wants nothing."""
    world = sim.world
    edges = wait_edges(world, world.plans)
    active = sim.deadlock_controller.containment
    held = set() if active is None else {r for r, _ in active.scope_identity}
    if active is not None and active.recovery_state.value not in (
        "installed",
        "executing",
    ):
        return f"incident held: {active.recovery_state.value}/{active.state.value}"
    cycles = cyclic_components(edges)
    if cycles:
        inside = [bool(set(c) & held) for c in cycles]
        return "cycle with incident robots" if any(inside) else "cycle outside"
    waiting = {r for r, _ in edges}
    ends = {b for _, b in edges if b not in waiting}
    if ends & held:
        return "chain to finished incident robot"
    if any(world.robots[b].active_task_id is None for b in ends):
        return "chain to idle robot"
    return "other"


class Clock:
    """Wall time spent in the group planner; the kernel itself never sees it."""

    seconds = 0.0
    calls = 0


def timed(function):
    def wrapper(*args, **kwargs):
        began = time.perf_counter()
        try:
            return function(*args, **kwargs)
        finally:
            Clock.seconds += time.perf_counter() - began
            Clock.calls += 1

    return wrapper


for _name in ("plan_group", "build_recovery_proposal"):
    setattr(kernel, _name, timed(getattr(kernel, _name)))


def customer(task_id: str | None) -> bool:
    return task_id is not None and not task_id.startswith(YIELD_PREFIX)


def share(values: list[int], q: float) -> int | None:
    return (
        sorted(values)[min(len(values) - 1, int(q * len(values)))] if values else None
    )


def run(job: Job) -> dict:
    """verdict: drained; escalated (stuck and said why); frozen or livelock (stuck
    silently, proved by a repeated state); unsafe; crash; horizon (censored)."""
    Clock.seconds, Clock.calls = 0.0, 0
    sim = build(job)
    end = job.release_until + job.drain
    count, bystander = Counter(), Counter()
    seen: dict[tuple, int] = {}
    backlog: list[int] = []
    still = worst_repeat = 0
    verdict = detail = drained_at = None
    while sim.world.tick < end and verdict is None:
        try:
            sim.tick()
            check_safety(sim)
        except (UnsafeState, AssertionError) as error:
            verdict, detail = "unsafe", str(error)
            break
        except Exception as error:  # a crash is a result, not a script failure
            text = str(error).split(" ActionRef")[0]
            verdict, detail = "crash", f"{type(error).__name__}: {text}"
            break
        world, active = sim.world, sim.deadlock_controller.containment
        moving = {r for r, x in world.robots.items() if x.active_action_ref}
        count["moves"] += len(moving)
        still = 0 if moving else still + 1
        worst_repeat = max([worst_repeat, *sim.interventions.values()])
        live = active is not None and active.recovery_state in LIVE
        scope = set() if active is None else {r for r, _ in active.scope_identity}
        for r, plan in world.plans.items():
            if r not in scope and todo(plan):
                bystander["with" if scope else "without", r in moving] += 1
            if r in moving:
                continue
            if not todo(plan):
                count["finished_held"] += live and r in scope
            else:
                count["contained" if r in scope and not live else "blocked"] += 1
        unfinished = [
            t
            for t in world.tasks.values()
            if customer(t.id) and t.status is not TaskStatus.COMPLETED
        ]
        if world.tick % 50 == 0 and world.tick <= job.release_until:
            backlog.append(len(unfinished))
        if world.tick <= job.release_until:
            continue
        if not unfinished:
            verdict, drained_at = "drained", world.tick
        elif job.delay == 0 and job.events is None:
            key = fingerprint(sim)
            if key in seen:
                verdict = "frozen" if still > world.tick - seen[key] else "livelock"
            seen[key] = world.tick
        elif still > 60:
            verdict = "frozen"
    if verdict in ("frozen", "livelock"):
        detail = shape(sim)
        if sim.escalations:
            verdict = "escalated"
            detail = "; ".join(sorted({e.reason for e in sim.escalations.values()}))
    world = sim.world
    done = {
        e.task_id: e.tick
        for e in sim.trace.events
        if e.kind.value == "task-status-changed"
        and customer(e.task_id)
        and ("to", "completed") in e.details
    }
    real = [t for t in world.tasks.values() if customer(t.id)]
    flow = [done[t.id] - t.release_tick for t in real if t.id in done]
    log = Counter(e["event"] for e in sim.log)
    opened = {}
    waits = []
    for e in sim.log:
        if e["event"] == "contain":
            opened[tuple(e["scope"])] = e["tick"]
        elif e["event"] == "install" and tuple(e["scope"]) in opened:
            waits.append(e["tick"] - opened.pop(tuple(e["scope"])))
    return {
        "policy": job.policy,
        "seed": job.seed,
        "K": job.horizon,
        "verdict": verdict or "horizon",
        "detail": detail,
        "ticks": world.tick,
        "released": len(real),
        "completed": len(done),
        "drained_at": drained_at,
        "done_ticks": sorted(done.values()),
        "flow": sorted(flow),
        "oldest_open": max(
            (world.tick - t.release_tick for t in real if t.id not in done), default=0
        ),
        "backlog": backlog,
        "moves": count["moves"],
        "contained": count["contained"],
        "finished_held": count["finished_held"],
        "blocked": count["blocked"],
        "bystander": [
            bystander["with", True],
            bystander["with", False],
            bystander["without", True],
            bystander["without", False],
        ],
        "incidents": log["contain"],
        "installs": log["install"],
        "yields": log["yield"],
        "late": log["late-result"],
        "deadlines": log["solver-deadline"],
        "stale_reports": log["stale-report"],
        "solved_by": dict(
            Counter(e["solver"] for e in sim.log if e["event"] == "proposal")
        ),
        "staged": sum(len(e["staged"]) for e in sim.log if e["event"] == "proposal"),
        "worst_repeat": worst_repeat,
        "install_wait": waits,
        "scope_sizes": [len(e["scope"]) for e in sim.log if e["event"] == "install"],
        "failures": dict(
            Counter(
                e.get("reason")
                for e in sim.log
                if e["event"] in ("planning-failed", "install-failed")
            )
        ),
        "escalations": [
            [e.reason, list(e.scope), [list(b) for b in e.blockers]]
            for e in sim.escalations.values()
        ],
        "outcomes": dict(
            Counter(e["outcome"] for e in sim.log if e["event"] == "confirm")
        ),
        "solver_calls": Clock.calls,
        "solver_seconds": round(Clock.seconds, 3),
    }


def pool(jobs: list[Job], function=run) -> list[dict]:
    with ProcessPoolExecutor(min(WORKERS, os.cpu_count() or 2)) as workers:
        return list(workers.map(function, jobs, chunksize=4))


__all__ = ["ActionStatus", "Job", "build", "obligations", "pool", "replace", "run"]
