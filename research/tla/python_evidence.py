"""Evidence from the unmodified simulator, without and with TLC.

    uv run --frozen python research/tla/python_evidence.py sweep        # seeds
    uv run --frozen python research/tla/python_evidence.py starvation   # backlog
    uv run --frozen python research/tla/python_evidence.py conformance  # needs TLC

Each command writes results/<command>.json.
"""

from __future__ import annotations

import json
import os
import sys
import time
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from bridge import check_trace, record_run
from instances import FOUR, four_robot_simulator
from run import RESULTS

from mapf_splice.confirm import cyclic_components
from mapf_splice.delay import DeterministicDelaySchedule
from mapf_splice.domain import ActionStatus, Cell, Task
from mapf_splice.recovery import RecoveryState
from mapf_splice.scenario import load_scenario
from mapf_splice.simulation import DeterministicSimulator
from mapf_splice.trace import EventKind
from mapf_splice.workload import SeededTaskStream

FROZEN_AFTER = 60  # ticks without any action start or completion
LIVE = (RecoveryState.INSTALLED, RecoveryState.EXECUTING)
MOTION = (EventKind.ACTION_STARTED, EventKind.ACTION_COMPLETED)


def seeded_simulator(
    seed: int, horizon: int, until: int, random_start: bool = False,
    delay: DeterministicDelaySchedule | None = None,
) -> DeterministicSimulator:
    scenario = load_scenario(FOUR)
    sim = DeterministicSimulator.from_scenario(scenario, committed_horizon=horizon)
    sim.task_stream = SeededTaskStream(scenario, seed, until, random_start)
    sim.task_stream.prepare_initial_tasks(sim.world)
    if delay is not None:
        sim.delay_schedule = delay
    return sim


def blocking_shape(sim: DeterministicSimulator, scope: set[str], horizon: int) -> str:
    """Name the wait structure of a motionless world."""
    world = sim.world
    occupied, whole, first = world.occupied_cells(), [], []
    for r, plan in world.plans.items():
        todo = [a for a in plan.actions if a.status is not ActionStatus.COMPLETED]
        atomic_window = (
            r not in scope and not world.reservations.plan_initialized(plan)
        )
        span = horizon if atomic_window else 1
        for index, action in enumerate(todo[:span]):
            blockers = {
                robot
                for conflict in world.reservations.conflicts_for(
                    action, occupied=occupied)
                for robot in (*(o.robot_id for o in conflict.reserved_by),
                              conflict.occupied_by)
                if robot is not None
            }
            if r in scope:
                blockers |= {
                    d.robot_id for d in action.dependencies
                    if d.robot_id != r
                    and world.action(d).status is not ActionStatus.COMPLETED
                }
            whole += [(r, b) for b in blockers]
            first += [(r, b) for b in blockers if index == 0]

    def mixed(edges) -> bool:
        return any(set(c) & scope and set(c) - scope for c in cyclic_components(edges))

    if mixed(first):
        return "participant/outsider cycle"
    if mixed(whole):
        return "participant/outsider cycle through the atomic K-window"
    if cyclic_components(whole):
        return "outsider-only cycle that blocks participants"
    return "other"


def outcome(job: tuple[int, int, int, bool]) -> dict:
    seed, horizon, until, random_start = job
    sim = seeded_simulator(seed, horizon, until, random_start)
    last_motion = seen = 0
    first_scope = None
    first_resolution = None
    waits = 0
    stalled = False
    while sim.world.tick < until + 400:
        sim.tick()
        events, seen = sim.trace.events[seen:], len(sim.trace.events)
        kinds = {e.kind for e in events}
        stalled |= EventKind.RECOVERY_ADMISSION_STALLED in kinds
        if kinds & set(MOTION):
            last_motion = sim.world.tick
        active = sim.deadlock_controller.containment
        if EventKind.RECOVERY_INSTALL_SUCCEEDED in kinds and first_scope is None:
            first_scope = [r for r, _ in active.scope_identity]
        if first_scope is not None and first_resolution is None:
            waits += EventKind.RECOVERY_ADMISSION_EXTERNAL_WAIT in kinds
            if EventKind.RECOVERY_COMPLETED in kinds:
                first_resolution = "completed"
        if sim.world.tick - last_motion > FROZEN_AFTER:
            break
    active = sim.deadlock_controller.containment
    frozen = sim.world.tick - last_motion > FROZEN_AFTER
    stuck = frozen and active is not None and active.recovery_state in LIVE
    if first_scope is not None and first_resolution is None:
        first_resolution = "frozen" if stuck else "other"
    shape = None
    if stuck:
        shape = blocking_shape(sim, {r for r, _ in active.scope_identity}, horizon)
    return {
        "seed": seed, "K": horizon, "random_start": random_start,
        "first_scope": first_scope, "first_recovery": first_resolution,
        "external_wait_ticks_first_recovery": waits,
        "frozen_during_recovery": stuck, "shape": shape,
        "last_motion_tick": last_motion, "admission_stalled": stalled,
    }


def pool_map(function, jobs):
    with ProcessPoolExecutor(min(10, os.cpu_count() or 2)) as pool:
        return list(pool.map(function, jobs, chunksize=4))


def sweep() -> dict:
    default = pool_map(outcome, [(s, 3, 40, False) for s in range(300)])
    wide = pool_map(outcome, [(s, k, 150, r) for s in range(100)
                              for k in (3, 4, 5) for r in (False, True)])
    waited = [r for r in wide if r["external_wait_ticks_first_recovery"]]
    return {
        "frozen_means": f"no action start/completion for {FROZEN_AFTER} ticks while "
                        "the recovery is INSTALLED or EXECUTING",
        "default_start": {
            "definition": "seeds 0-299, K=3, checked-in initial tasks, seeded "
                          "generator releasing until tick 40",
            "runs": len(default),
            "first_recovery": dict(Counter(str(r["first_recovery"]) for r in default)),
            "first_scopes": dict(Counter(str(r["first_scope"]) for r in default)),
            "first_recovery_after_external_wait": dict(Counter(
                r["first_recovery"] for r in default
                if r["external_wait_ticks_first_recovery"])),
            "first_frozen_seeds": [
                r["seed"] for r in default if r["first_recovery"] == "frozen"][:10],
        },
        "wide": {
            "definition": "seeds 0-99, K in 3..5, fixed and random initial tasks, "
                          "generator releasing until tick 150",
            "runs": len(wide),
            "frozen_during_recovery": sum(r["frozen_during_recovery"] for r in wide),
            "shapes": dict(Counter(r["shape"] for r in wide if r["shape"])),
            "first_recovery_after_external_wait": dict(
                Counter(r["first_recovery"] for r in waited)),
        },
        "runs_with_admission_stalled": sum(
            r["admission_stalled"] for r in (*default, *wide)),
    }


def backlog_run(job: tuple[int, bool]) -> dict:
    """R4 repeats (13,16) -> (12,16), R1's goal; optionally one last trip away."""
    count, leave = job
    sim = four_robot_simulator()
    trips = [((13, 16), (12, 16))] * count + [((13, 16), (14, 16))] * leave
    for number, (pickup, drop) in enumerate(trips, 1):
        name = f"G{number:04d}"
        sim.world.tasks[name] = Task(name, Cell(*pickup), Cell(*drop), 21)
    done = None
    while sim.world.tick < 400 and done is None:
        sim.tick()
        done = next((e.tick for e in sim.trace.events[-40:]
                     if e.kind is EventKind.RECOVERY_COMPLETED), None)
    return {
        "round_trips": count, "r4_leaves_at_the_end": leave,
        "recovery_completed_tick": done,
        "external_wait_ticks": len({
            e.tick for e in sim.trace.events
            if e.kind is EventKind.RECOVERY_ADMISSION_EXTERNAL_WAIT}),
    }


def starvation() -> dict:
    counts = (0, 5, 10, 20, 40)
    return {
        "definition": "synthetic backlog, not producible by the seeded generator; "
                      "completed_tick null = not completed by tick 400",
        "runs": pool_map(backlog_run, [(n, leave) for leave in (True, False)
                                       for n in counts]),
    }


def conform(job: tuple[int, int, bool, int]) -> dict | None:
    seed, horizon, delayed, incident = job
    delay = DeterministicDelaySchedule(seed, 0.35, 1, 3) if delayed else None
    sim = seeded_simulator(seed, horizon, 100, seed % 2 == 1, delay)
    try:
        instance, states, ticks = record_run(sim, 300, incident)
    except RuntimeError:
        return None
    states, ticks = states[:400], ticks[:400]
    verdict = check_trace(instance, states, horizon)
    waits = {e.tick for e in sim.trace.events
             if e.kind is EventKind.RECOVERY_ADMISSION_EXTERNAL_WAIT
             and ticks[0] <= e.tick <= ticks[-1]}
    return {
        "seed": seed, "K": horizon, "delays": delayed, "incident": incident,
        "participants": sorted(instance.paths), "states": len(states),
        "final": states[-1]["rstate"], "external_wait_ticks": len(waits),
        "accepted": verdict.accepted, "matched": verdict.matched,
    }


def conformance() -> dict:
    jobs = [(s, k, d, i) for s in range(1, 9) for k in (3, 4, 5)
            for d in (False, True) for i in (1, 2)]
    jobs += [(1043, 3, False, 2), (1043, 3, False, 3)]
    rows = [r for r in pool_map(conform, jobs) if r is not None]
    return {
        "definition": "real incidents projected onto SharedTraffic and replayed by "
                      "TLC; at most 400 aligned states each",
        "runs_without_such_incident": len(jobs) - len(rows),
        "incidents": len(rows),
        "accepted": sum(r["accepted"] for r in rows),
        "aligned_states": sum(r["states"] for r in rows),
        "completed_after_external_wait": sum(
            r["final"] == "COMPLETED" and r["external_wait_ticks"] > 0 for r in rows),
        "rows": rows,
    }


COMMANDS = {"sweep": sweep, "starvation": starvation, "conformance": conformance}


def main() -> int:
    if len(sys.argv) != 2 or sys.argv[1] not in COMMANDS:
        raise SystemExit(__doc__)
    name, began = sys.argv[1], time.monotonic()
    result = COMMANDS[name]()
    result["wall_seconds"] = round(time.monotonic() - began, 1)
    target = Path(RESULTS) / f"{name}.json"
    target.write_text(json.dumps(result, indent=1) + "\n", encoding="utf-8")
    print(json.dumps({k: v for k, v in result.items() if k != "rows"}, indent=1))
    return 0 if result.get("accepted") == result.get("incidents") else 1


if __name__ == "__main__":
    sys.exit(main())
