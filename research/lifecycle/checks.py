"""Every TLC run of this study with the outcome declared before it was looked at.

    uv run --frozen python research/lifecycle/checks.py [quick|all] [name ...]

``expect`` names the property that must be violated; "" means the full state space
was searched without a violation.  Anything else, a timeout included, is a failure.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from pathlib import Path

from model import (
    CACHE,
    STATS,
    VIOLATED,
    Check,
    conforms,
    explore,
    find_java,
    random_small,
)

HERE = Path(__file__).resolve().parent
SAFE = (
    "VertexExclusion",
    "MotionExclusion",
    "ExclusiveClaims",
    "RunningAuthorized",
    "AuthorityBounded",
    "NoOrphan",
    "OutsidersUntouched",
    "StuckIsExplained",
)
DONE, OTHERS = ("EventuallyDone",), ("OthersEventuallyDone",)


def tick_checks() -> list[Check]:
    small = {n: random_small(n) for n in (341, 524, 611, 900, 915)}
    found = []

    def add(name, n, props, expect="", handoff="install", loop=(), **kw):
        found.append(
            Check(
                f"tick/{name}-{n}",
                replace(small[n], loop=loop),
                handoff,
                props,
                expect,
                **kw,
            )
        )

    for n in small:
        add("any-scope", n, SAFE, any_scope=True)
        add("finishes", n, DONE, temporal=True)
        add("v0.1-freezes", n, DONE, "EventuallyDone", "goals", temporal=True)
    for n in (341, 524, 900):
        add("any-duration-safe", n, SAFE, durations=(1, 2))
        add("any-duration-finishes", n, DONE, temporal=True, durations=(1, 2))
    for n in (524, 611, 900, 915):
        for r in ("R1", "R2", "R3"):
            add(f"endless-{r}", n, OTHERS, temporal=True, loop=(r,))
    add(
        "no-yield-starves",
        611,
        OTHERS,
        "OthersEventuallyDone",
        temporal=True,
        loop=("R2",),
        yields=False,
    )
    add("deps-freezes", 900, DONE, "EventuallyDone", "deps", temporal=True)
    add("deps-any-scope", 900, SAFE, handoff="deps", any_scope=True)
    for n in (341, 900):
        add(
            "mutant-open-scope",
            n,
            SAFE,
            "NoOrphan",
            any_scope=True,
            mutations=("open-scope",),
        )
    add(
        "mutant-no-quiescence",
        900,
        SAFE,
        "RunningAuthorized",
        any_scope=True,
        mutations=("no-quiescence",),
    )
    add(
        "mutant-ignore-deps",
        900,
        DONE,
        "EventuallyDone",
        temporal=True,
        mutations=("ignore-deps",),
    )
    add("probe-second-splice", 900, ("ProbeSecondSplice",), "ProbeSecondSplice")
    add("probe-staged", 900, ("ProbeStaged",), "ProbeStaged", any_scope=True)
    return found


@dataclass(frozen=True)
class Protocol:
    id: str
    props: tuple[str, ...]
    expect: str = ""
    robots: int = 3
    steps: int = 2
    jobs: int = 1
    gens: int = 3
    fails: int = 2
    mutations: tuple[str, ...] = ()
    fair: bool = False


HANDOFF = (
    "BodyIsCovered",
    "AuthorityIsCurrent",
    "NoOrphan",
    "WorkIsReal",
    "PlanFitsPlace",
    "SpliceIsExact",
)
GROUPS = {
    3: "{{R1, R2}, {R2, R3}, {R1, R2, R3}}",
    4: "{{R1, R2}, {R2, R3}, {R1, R2, R3}, {R3, R4}}",
}
PROTOCOL = [
    Protocol("handoff/safe-new-tasks", HANDOFF, steps=1, jobs=2, fails=1),
    Protocol("handoff/safe-two-steps", HANDOFF),
    Protocol("handoff/safe-disjoint", HANDOFF, robots=4, steps=1, jobs=2, fails=1),
    Protocol(
        "handoff/finishes-new-tasks",
        ("Finishes", "IncidentEnds"),
        steps=1,
        jobs=2,
        fails=1,
        fair=True,
    ),
    Protocol(
        "handoff/finishes-two-steps", ("Finishes", "IncidentEnds"), fails=1, fair=True
    ),
    Protocol(
        "handoff/silent-solver",
        ("IncidentEnds",),
        "IncidentEnds",
        gens=2,
        fails=1,
        mutations=("silent-solver",),
        fair=True,
    ),
    Protocol(
        "handoff/silent-solver-deadline",
        ("Finishes", "IncidentEnds"),
        gens=2,
        fails=1,
        mutations=("silent-solver", "deadline"),
        fair=True,
    ),
    *(
        Protocol(f"handoff/mutant-{m}", HANDOFF, expect, jobs=2, mutations=(m,))
        for m, expect in (
            ("any-report", "WorkIsReal"),
            ("keep-satisfied", "NoOrphan"),
            ("open-scope", "NoOrphan"),
            ("no-quiescence", "AuthorityIsCurrent"),
            ("trust-solver", "SpliceIsExact"),
            ("partial", "SpliceIsExact"),
        )
    ),
    Protocol(
        "handoff/mutant-trust-solver-place",
        ("PlanFitsPlace",),
        "PlanFitsPlace",
        jobs=2,
        mutations=("trust-solver",),
    ),
    *(
        Protocol(f"handoff/probe-{p}", (p,), p)
        for p in ("ProbeChained", "ProbeStaleReport", "ProbeLateAnswer")
    ),
    Protocol(
        "handoff/probe-ProbeDisjoint", ("ProbeDisjoint",), "ProbeDisjoint", robots=4
    ),
]
TEMPORAL = {"SpliceIsExact", "Finishes", "IncidentEnds"}


def run_protocol(p: Protocol, timeout: int = 100) -> dict:
    robots = ", ".join(f"R{i}" for i in range(1, p.robots + 1))
    mutations = ", ".join(f'"{m}"' for m in p.mutations)
    config = [
        f"SPECIFICATION {'FairSpec' if p.fair else 'Spec'}",
        "CHECK_DEADLOCK FALSE",
        "CONSTANTS",
        f"  Robots = {{{robots}}}",
        "  Groups <- G",
        f"  Steps = {p.steps}",
        f"  Jobs = {p.jobs}",
        f"  MaxGen = {p.gens}",
        f"  Fails = {p.fails}",
        f"  Mut = {{{mutations}}}",
        *(f"  {r} = {r}" for r in robots.split(", ")),
        *(f"{'PROPERTY' if x in TEMPORAL else 'INVARIANT'} {x}" for x in p.props),
    ]
    work = Path(tempfile.mkdtemp(dir=CACHE / "tmp"))
    began = time.monotonic()
    try:
        shutil.copy(HERE / "specs/Handoff.tla", work)
        (work / "MC.cfg").write_text("\n".join(config) + "\n")
        (work / "MC.tla").write_text(
            "---- MODULE MC ----\nEXTENDS Handoff\n"
            f"CONSTANTS {robots}\nG == {GROUPS[p.robots]}\n====\n"
        )
        text = subprocess.run(
            [
                find_java(),
                "-Xmx3g",
                "-XX:+UseParallelGC",
                "-XX:ParallelGCThreads=2",
                "-cp",
                str(CACHE / "tla2tools.jar"),
                "tlc2.TLC",
                "-workers",
                "3",
                "-noGenerateSpecTE",
                "-fp",
                "0",
                "-metadir",
                str(work / "states"),
                "MC",
            ],
            cwd=work,
            capture_output=True,
            text=True,
            timeout=timeout,
        ).stdout
    finally:
        shutil.rmtree(work, ignore_errors=True)
    found = VIOLATED.search(text)
    if found:
        got = found.group(1)
    elif "Temporal properties were violated" in text:
        got = p.props[0]
    elif "No error has been found" in text:
        got = ""
    else:
        raise RuntimeError(text[-1500:])
    distinct, queue = STATS.findall(text)[-1]
    if not got and queue != "0":
        raise RuntimeError("states left on queue")
    return {
        "got": got,
        "states": int(distinct.replace(",", "")),
        "seconds": round(time.monotonic() - began, 1),
    }


def run_tick(check: Check) -> dict:
    out = explore(check, {}, timeout=100)
    return {
        "got": out.violated or "",
        "states": out.distinct,
        "depth": out.depth,
        "oracle": len(out.oracle),
        "rounds": out.rounds,
        "seconds": out.seconds,
    }


# Real runs, replayed as model behaviours.  The last two must be refused.
REPLAYS = (
    1836,
    1036,
    900,
    121,
    2975,
    2904,
    2864,
    2844,
    2830,
    2820,
    2813,
    2782,
    2769,
    2736,
    2728,
    2705,
    2674,
    2641,
    2615,
    2581,
    2542,
    2485,
    2476,
    2417,
)


def tamper(states: list) -> None:
    """One robot loses its authority between two ticks."""
    index = next(
        i
        for i, s in enumerate(states)
        if s["h"]["R1"] and not s["rem"]["R1"] or s["h"]["R1"] > 1
    )
    states[index]["h"]["R1"] -= 1


def run_replay(item) -> dict:
    name, seed, policy, handoff, change, _ = item
    began = time.monotonic()
    ok, steps, splices = conforms(
        random_small(seed), policy, handoff=handoff, change=change
    )
    return {
        "got": "" if ok else "refused",
        "states": steps,
        "splices": splices,
        "seconds": round(time.monotonic() - began, 1),
    }


def replays() -> list[tuple]:
    items = [(f"replay/F-{n}", n, "F++", "install", None, "") for n in REPLAYS]
    items += [(f"replay/v0.1-{n}", n, "A++", "goals", None, "") for n in (341, 900)]
    items += [
        ("replay/tampered-900", 900, "F++", "install", tamper, "refused"),
        (
            "replay/mutant-ignore-deps-900",
            900,
            "F++ !ignore-deps",
            "install",
            None,
            "refused",
        ),
    ]
    return items


QUICK = (
    "tick/any-scope-341",
    "tick/finishes-341",
    "tick/v0.1-freezes-341",
    "tick/mutant-open-scope-341",
    "tick/probe-second-splice-900",
    "handoff/safe-new-tasks",
    "handoff/finishes-new-tasks",
    "handoff/silent-solver",
    "handoff/mutant-",
    "handoff/probe-ProbeChained",
    "replay/F-1836",
    "replay/F-900",
    "replay/tampered",
    "replay/mutant",
)


def main(arguments: list[str]) -> int:
    chosen = (
        QUICK
        if not arguments or arguments[0] == "quick"
        else (("",) if arguments[0] == "all" else tuple(arguments))
    )
    work = [(c.id, c.expect, run_tick, c) for c in tick_checks()]
    work += [(p.id, p.expect, run_protocol, p) for p in PROTOCOL]
    work += [(i[0], i[5], run_replay, i) for i in replays()]
    work = [w for w in work if w[0].startswith(chosen)]
    (CACHE / "tmp").mkdir(parents=True, exist_ok=True)

    def one(item):
        name, expect, function, argument = item
        try:
            row = function(argument)
        except (RuntimeError, subprocess.TimeoutExpired) as error:
            row = {"got": f"ERROR {str(error)[-300:]}", "states": 0, "seconds": 0}
        return {"id": name, "expect": expect, "ok": row["got"] == expect, **row}

    began = time.monotonic()
    with ThreadPoolExecutor(6) as threads:
        rows = []
        for row in threads.map(one, work):
            rows.append(row)
            print(
                f"{'ok ' if row['ok'] else 'BAD'} {row['id']:38} "
                f"{row['got'] or 'complete, no violation':26} "
                f"{row['states']:>9} {row['seconds']:>6}s",
                flush=True,
            )
    good = sum(r["ok"] for r in rows)
    print(f"{good}/{len(rows)} as declared in {time.monotonic() - began:.0f}s")
    if arguments and arguments[0] == "all":
        path = HERE / "results/tlc.json"
        path.parent.mkdir(exist_ok=True)
        path.write_text(json.dumps(rows, indent=1) + "\n")
    return 0 if good == len(rows) else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
