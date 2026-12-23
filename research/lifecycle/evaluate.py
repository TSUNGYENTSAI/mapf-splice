"""Held-out comparison of recovery policies.

    uv run --frozen python research/lifecycle/evaluate.py [group ...]

Seeds start at 30000.  Development used 0-300; the held-out runs at 10000 and 20000
each led to a change (see below), so they count as development now.  Every
policy gets the same task list, released at the same ticks whether or not it keeps
up.  Arrivals stop at ``until``, then the fleet has 1200 ticks to finish.

Criteria, written down before the first run of this file
  C1  no unsafe state and no crash in any policy without a deliberate defect
  C2  F++ finishes every feasible batch; what it does not finish is escalated with a
      reason, never frozen silently or repeating itself
  C3  F++ has finished at least as many tasks as A and A++ at ticks 100, 200, 300 and
      at the end of arrivals, so success is not bought by holding traffic back
  C4  where waiting is enough (open-floor, runs that v0.1 finishes) F++ needs at most
      5 % more flow time than v0.1
  C5  F++ is preferred to D++ only if D++ fails somewhere or holds robots longer
  C6  replanning the whole fleet (G++) is not better than the local scope; otherwise
      local recovery is not worth its complexity
  C7  the impossible swap is escalated after one solver call

Changed after the first held-out run, before the others: runner.fingerprint asked
idle robots for a goal (measurement only), and open-floor turned out to be no
negative control, because v0.1 freezes there too.  "waiting" replaces it: the cases
of the packet that v0.1 finishes by itself.

Second version.  On passing-bay, single-access and two-lanes the first run escalated
often, although an independent search solved every one of those groups.  The planner
guessed where robots should step aside; it now searches (solvers.solve_keeper).
The old results are kept in results/guessed-refuges.

Third version.  Seed 20032 ran into a livelock that the intervention budget stopped:
robots that had made room waited for a plan generation and were set free when their
keeper was replanned.  They now wait for its task phase.  Old results:
results/wait-for-generation.  "mazes" are generated maps, one per seed, added here;
no version was tried on them before this run.
"""

from __future__ import annotations

import hashlib
import json
import sys
import time
from collections import Counter
from pathlib import Path

from mazes import write
from runner import FOUR, Job, pool, share

sys.path.append(str(Path(__file__).resolve().parents[1] / "tla"))
from run import CACHE  # noqa: E402

HERE = Path(__file__).resolve().parent
MAPS = "research/lifecycle/scenarios/"
HELD = 30_000


def on(name: str) -> str:
    if name.startswith("maze-"):
        return str(write(CACHE / "mazes", int(name[5:])))
    return FOUR if name == "four" else f"{MAPS}{name}/scenario.json"


def jobs(policies, name="four", seeds=20, until=300, **more) -> list[Job]:
    return [
        Job(
            p,
            HELD + s,
            scenario=on(name),
            random_start=True,
            release_until=until,
            **more,
        )
        for p in policies
        for s in range(seeds)
    ]


COMPARED = ("A", "A++", "B++", "D++", "E++", "F++", "G++")
ABLATED = (
    "-handoff",
    "-planner",
    "-pibt",
    "-first-window",
    "-yield",
    "-single-file",
    "-failure-release",
    "-patience",
)
GROUPS = {
    "main": lambda: jobs(COMPARED, seeds=40),
    "horizon": lambda: [
        j
        for k in (4, 5)
        for d in (0.0, 0.3)
        for j in jobs(("A", "A++", "D++", "F++"), horizon=k, delay=d)
    ],
    **{
        f"map-{m}": lambda m=m: jobs(("A", "A++", "D++", "F++", "G++"), m)
        for m in (
            "blocks-eight",
            "passing-bay",
            "single-access",
            "two-lanes",
            "comb",
            "eight",
        )
    },
    "map-ring-six": lambda: jobs(("A", "A++", "D++", "F++"), "ring-six"),
    # apart from the others only because its searches take long
    "map-ring-six-whole": lambda: jobs(("G++",), "ring-six"),
    "mazes": lambda: [
        Job(
            p,
            HELD + n,
            scenario=on(f"maze-{HELD + n}"),
            random_start=True,
            release_until=150,
        )
        for p in ("A", "A++", "D++", "F++", "G++")
        for n in range(60)
    ],
    "waiting": lambda: [
        Job(p, 0, release_until=35, extra=((t, f"P{a}", f"D{b}"),))
        for p in ("A", "D++", "E++", "F++", "G++")
        for t in (21, 30, 31, 35)
        for a in range(1, 5)
        for b in range(1, 7)
    ],
    "control": lambda: jobs(("A", "D++", "E++", "F++", "G++"), "open-floor"),
    "latency": lambda: (
        jobs(("D++", "F++"), latency=5) + jobs(("D++", "F++"), "ring-six", latency=5)
    ),
    "events": lambda: [
        j
        for m in ("four", "ring-six", "blocks-eight", "single-access")
        for j in jobs(("F++",), m, until=150, events=1)
    ],
    "ablation": lambda: [
        j
        for m in ("four", "ring-six")
        for j in jobs([f"F++ {a}" for a in ABLATED], m, until=150)
    ],
    "300-seeds": lambda: [
        Job(p, s) for p in ("A", "A++", "D++", "F++") for s in range(300)
    ],
    "96-cases": lambda: [
        Job(p, 0, release_until=35, extra=((t, f"P{a}", f"D{b}"),))
        for p in ("A", "F", "A++", "D++", "F++ -yield", "F++")
        for t in (21, 30, 31, 35)
        for a in range(1, 5)
        for b in range(1, 7)
    ],
    # Added after the evaluation: option C of the roadmap, and the complete policy under
    # the conditions of the ablation.
    "conflict-based": lambda: jobs(("C", "C++"), seeds=40),
    "ablation-reference": lambda: [
        j for m in ("four", "ring-six") for j in jobs(("F++",), m, until=150)
    ],
    "impossible": lambda: [
        Job(p, HELD, scenario=on("no-passing"), extra=(), release_until=0)
        for p in ("A", "D++", "F++")
    ],
}


def summary(rows: list[dict]) -> dict:
    done = [t for r in rows for t in r["done_ticks"]]
    flow = [f for r in rows for f in r["flow"]]
    waits = [w for r in rows for w in r["install_wait"]]
    ended = Counter(r["verdict"] for r in rows)
    with_, stop, free, held = (sum(r["bystander"][i] for r in rows) for i in range(4))
    return {
        "runs": len(rows),
        "ended": dict(ended),
        "tasks": [len(done), sum(r["released"] for r in rows)],
        "by_100_200_300": [sum(t <= at for t in done) for at in (100, 200, 300)],
        "flow_mean": round(sum(flow) / len(flow), 1) if flow else None,
        "flow_p95": share(flow, 0.95),
        "flow_max": max(flow, default=None),
        "oldest_open": max(r["oldest_open"] for r in rows),
        "backlog": [
            round(sum(b) / len(b), 1)
            for b in zip(*(r["backlog"] for r in rows), strict=False)
        ],
        "installs": sum(r["installs"] for r in rows),
        "runs_with_second": sum(r["installs"] > 1 for r in rows),
        "refuted": sum(r["outcomes"].get("clear", 0) for r in rows),
        "yields": sum(r["yields"] for r in rows),
        "staged": sum(r["staged"] for r in rows),
        "solved_by": dict(sum((Counter(r["solved_by"]) for r in rows), Counter())),
        "scope": dict(
            sorted(Counter(n for r in rows for n in r["scope_sizes"]).items())
        ),
        "contained": sum(r["contained"] for r in rows),
        "blocked": sum(r["blocked"] for r in rows),
        "finished_held": sum(r["finished_held"] for r in rows),
        "install_wait_p95": share(waits, 0.95),
        "bystander_moving": [
            round(with_ / max(1, with_ + stop), 2),
            round(free / max(1, free + held), 2),
        ],
        "worst_repeat": max(r["worst_repeat"] for r in rows),
        "planner_failures": sum(r["failures"].get("no-solution", 0) for r in rows),
        "solver_calls": sum(r["solver_calls"] for r in rows),
        "solver_ms": round(
            1000
            * sum(r["solver_seconds"] for r in rows)
            / max(1, sum(r["solver_calls"] for r in rows)),
            1,
        ),
        "late": sum(r["late"] for r in rows),
        "stale_reports": sum(r["stale_reports"] for r in rows),
        "why": dict(
            Counter(r["detail"] for r in rows if r["verdict"] != "drained").most_common(
                3
            )
        ),
    }


def key(job: Job) -> str:
    where = job.scenario.split("/")[-2].replace("compact-four-robot", "four")
    parts = ["mazes" if where.startswith("maze-") else where, f"K{job.horizon}"]
    parts += [f"delay{job.delay}"] if job.delay else []
    parts += [f"latency{job.latency}"] if job.latency else []
    parts += ["events"] if job.events is not None else []
    return " ".join([*parts, job.policy])


def main(names: list[str]) -> int:
    unknown = set(names) - set(GROUPS)
    if unknown:
        raise SystemExit(f"unknown groups {sorted(unknown)}; choose from {[*GROUPS]}")
    frozen = {
        f: hashlib.sha256((HERE / f).read_bytes()).hexdigest()[:16]
        for f in ("kernel.py", "solvers.py", "adapter.py", "runner.py")
    }
    (HERE / "results").mkdir(exist_ok=True)
    for name in names or GROUPS:
        work, began = GROUPS[name](), time.monotonic()
        rows, table = pool(work), {}
        if name == "waiting":  # keep the cases that need no second intervention
            easy = {
                j.extra
                for j, r in zip(work, rows, strict=True)
                if j.policy == "A" and r["verdict"] == "drained"
            }
            pairs = [(j, r) for j, r in zip(work, rows, strict=True) if j.extra in easy]
            work, rows = [j for j, _ in pairs], [r for _, r in pairs]
        for job, row in zip(work, rows, strict=True):
            table.setdefault(key(job), []).append(row)
        out = {
            "group": name,
            "sources": frozen,
            "table": {k: summary(v) for k, v in table.items()},
            "not_drained": [
                [
                    key(j),
                    j.scenario.split("/")[-2],
                    j.seed,
                    r["verdict"],
                    r["detail"],
                    r["escalations"],
                ]
                for j, r in zip(work, rows, strict=True)
                if r["verdict"] != "drained"
                and j.policy not in ("A", "A++")
                and not j.policy.startswith("F++ -")
            ],
        }
        path = HERE / f"results/eval-{name}.json"
        path.write_text(json.dumps(out, indent=1) + "\n")
        print(f"== {name}: {len(work)} runs in {time.monotonic() - began:.0f}s")
        for k, s in out["table"].items():
            print(
                f"{k:34} {s['ended']} tasks {s['tasks']} at {s['by_100_200_300']} "
                f"flow {s['flow_mean']}/{s['flow_p95']} repeat {s['worst_repeat']}"
            )
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
