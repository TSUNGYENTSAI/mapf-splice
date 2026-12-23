"""How long may the kernel wait for a solver that answers late?

    uv run --frozen python research/lifecycle/deadline.py

Late and duplicate completion reports as in the "events" group of evaluate.py.  An
answer that arrives after the deadline is refused, because its incident is gone.
Runs end when every task is done or after LIMIT ticks.  There is no verdict from
"nothing moved for a while": a slow solver looks exactly like that.
"""

from __future__ import annotations

import json
from collections import Counter
from dataclasses import replace
from pathlib import Path

from evaluate import HELD
from runner import Job, build, check_safety, customer, pool

from mapf_splice.domain import TaskStatus

LIMIT = 6000
SEEDS = 20


def one(case: tuple[int, int | None, int]) -> dict:
    slowest, deadline, seed = case
    sim = build(Job("F++", seed, random_start=True, release_until=150, events=1))
    sim.policy = replace(sim.policy, deadline=deadline)
    sim.plant.solver = (0, slowest)
    world, finished = sim.world, None
    while finished is None and world.tick < LIMIT:
        sim.tick()
        check_safety(sim)
        if world.tick > 150 and all(
            t.status is TaskStatus.COMPLETED
            for t in world.tasks.values()
            if customer(t.id)
        ):
            finished = world.tick
    log = Counter(e["event"] for e in sim.log)
    return {
        "finished": finished,
        "late": log["late-result"],
        "expired": log["solver-deadline"],
        "installs": log["install"],
        "stale_reports": log["stale-report"],
    }


def main() -> None:
    cases = [
        (slowest, deadline, HELD + s)
        for slowest in (6, 30, 60)
        for deadline in (4, slowest + 1, None)
        for s in range(SEEDS)
    ]
    table: dict[str, list[dict]] = {}
    for (slowest, deadline, _), row in zip(cases, pool(cases, one), strict=True):
        table.setdefault(f"solver 0-{slowest}, deadline {deadline}", []).append(row)
    out = {}
    for name, rows in table.items():
        ends = sorted(r["finished"] or LIMIT for r in rows)
        out[name] = {
            "finished": sum(r["finished"] is not None for r in rows),
            "runs": len(rows),
            "median_tick": ends[len(ends) // 2],
            "last": ends[-1],
            **{
                k: sum(r[k] for r in rows)
                for k in ("installs", "late", "expired", "stale_reports")
            },
        }
        print(name, out[name])
    path = Path(__file__).resolve().parent / "results/deadline.json"
    path.write_text(json.dumps(out, indent=1) + "\n")


if __name__ == "__main__":
    main()
