"""Do the existing pytest files notice the faults that TLC notices?

    uv run --frozen python research/tla/python_mutants.py

Each mutant is a text change in a throw-away copy of ``src/`` below the ignored
cache directory.  The original tests then run against that copy.  The first row
is the unmodified copy and must pass.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

from baseline import BASELINE
from run import CACHE, HERE, RESULTS, ROOT

SKIPPED = ("test_web_", "test_story_media", "test_render", "test_documentation",
           "test_vendor", "test_inspect")
STUDY = ("test_splice_boundary.py", "test_traffic_counterexamples.py")


@dataclass(frozen=True)
class Mutant:
    name: str
    model: str  # the TLC experiment with the same change
    edits: tuple[tuple[str, str, str], ...] = ()  # file, old text, new text


DEPENDENCY = "and all_actions[dependency].status is not ActionStatus.COMPLETED"
CONFLICTS = "conflicts = self._conflicts_for(action, occupied, staged_owners)\n"
MUTANTS = (
    Mutant("unmodified copy", "-"),
    Mutant("no proposal identity check", "A-late-no-identity-no-ref", (
        ("recovery.py", "if proposal is not active.recovery_proposal:", "if False:"),
    )),
    Mutant("no version check in commit", "A-late-no-version", (
        ("recovery.py", "                or robot.plan_version != version\n"
                        "                or plan.version != version\n", ""),
    )),
    Mutant("no position check in commit", "A-late-no-position", (
        ("recovery.py", "if robot.position != proposal.starts[robot_id]:",
         "if False:"),
    )),
    Mutant("no task-phase check in commit", "A-late-no-phase", (
        ("recovery.py", "                or current_phase_goal(world, robot_id) "
                        "!= proposal.goals[robot_id]\n", ""),
    )),
    Mutant("recovery ignores non-participants", "B-mut-bypass-ledger", (
        ("traffic.py", CONFLICTS, CONFLICTS + (
            "                conflicts = tuple(\n"
            "                    c for c in conflicts\n"
            "                    if c.occupied_by in request.participants\n"
            "                    or any(o.robot_id in request.participants\n"
            "                           for o in c.reserved_by)\n"
            "                )\n")),
    )),
    Mutant("granted predecessor is enough at admission", "B-mut-granted-dep", (
        ("traffic.py", DEPENDENCY, DEPENDENCY + (
            "\n                        and dependency not in staged_refs"
            "\n                        and dependency not in self._resources_by_action"
        )),
    )),
    Mutant("no cross-robot dependency checks", "B-mut-no-deps-progress", (
        ("traffic.py", "if dependency.robot_id != robot_id\n",
         "if dependency is None\n"),
        ("simulation.py",
         "self.world.action(dependency).status is not ActionStatus.COMPLETED\n",
         "False\n"),
    )),
    Mutant("external wait is a terminal stall", "B-mut-external-stalls", (
        ("simulation.py", "            and not result.has_external_block\n", ""),
    )),
    Mutant("stall ignores running and committed work",
           "B-mut-stall-ignores-running", (
        ("simulation.py", "            and not running\n"
                          "            and not committed\n", ""),
    )),
)


def pytest_on(copy, files: list[str]) -> dict:
    env = os.environ | {"PYTHONPATH": str(copy / "src"),
                        "MAPF_STUDY_KERNEL": str(copy), "TMPDIR": str(copy / "tmp"),
                        "PYTHONDONTWRITEBYTECODE": "1"}
    (copy / "tmp").mkdir(exist_ok=True)
    where = subprocess.run(
        [sys.executable, "-c", "import mapf_splice; print(mapf_splice.__file__)"],
        env=env, capture_output=True, text=True, cwd=ROOT).stdout
    if not where.startswith(str(copy)):
        raise RuntimeError(f"tests would import {where!r}, not the mutated copy")
    done = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", *files],
        env=env, capture_output=True, text=True, cwd=ROOT, timeout=300)
    if done.returncode not in (0, 1):
        raise RuntimeError(done.stdout[-2000:] + done.stderr[-2000:])
    failed = re.findall(r"^(?:FAILED|ERROR) \S*/(\S+)", done.stdout, re.M)
    return {"caught": done.returncode == 1, "failures": len(failed),
            "examples": failed[:3], "summary": done.stdout.strip().splitlines()[-1]}


def run_mutant(item: tuple[int, Mutant]) -> dict:
    number, mutant = item
    copy = CACHE / "python-mutants" / str(number)
    shutil.rmtree(copy, ignore_errors=True)
    for folder in ("src/mapf_splice", "schemas"):  # same relative layout
        shutil.copytree(BASELINE / folder, copy / folder,
                        ignore=shutil.ignore_patterns("__pycache__"))
    for name, old, new in mutant.edits:
        path = copy / "src" / "mapf_splice" / name
        text = path.read_text(encoding="utf-8")
        if text.count(old) != 1:
            raise RuntimeError(f"{mutant.name}: {text.count(old)} matches in {name}")
        path.write_text(text.replace(old, new), encoding="utf-8")
    existing = [str(p) for p in sorted((BASELINE / "tests").glob("test_*.py"))
                if not p.name.startswith(SKIPPED)]
    result = {
        "mutant": mutant.name, "tlc_experiment": mutant.model,
        "existing_tests": pytest_on(copy, existing),
        "study_tests": pytest_on(copy, [str(HERE / "tests" / n) for n in STUDY]),
    }
    shutil.rmtree(copy)
    return result


def main() -> int:
    began = time.monotonic()
    with ThreadPoolExecutor(min(10, (os.cpu_count() or 2) // 2)) as pool:
        rows = list(pool.map(run_mutant, enumerate(MUTANTS)))
    for row in rows:
        print(f"{row['mutant']:<46}"
              f"existing: {row['existing_tests']['summary']:<42}"
              f"study: {row['study_tests']['summary']}")
        print(f"{'':<8}{row['existing_tests']['examples']}")
    payload = {"skipped_existing_files": SKIPPED, "rows": rows,
               "wall_seconds": round(time.monotonic() - began, 1)}
    (RESULTS / "python_mutants.json").write_text(
        json.dumps(payload, indent=1) + "\n", encoding="utf-8")
    control = rows[0]
    return int(control["existing_tests"]["caught"] or control["study_tests"]["caught"])


if __name__ == "__main__":
    sys.exit(main())
