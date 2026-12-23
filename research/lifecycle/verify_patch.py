"""Apply patches/*.patch to a copy of src and run the tests against that copy.

The repository sources stay untouched.  Expected: the terminal-stall test fails without
the patch and passes with it, and the existing suite gives the same result either way.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.append(str(ROOT / "research/tla"))
from baseline import BASELINE  # noqa: E402
from run import CACHE  # noqa: E402


def suite(copy: Path, *files: str) -> tuple[int, int]:
    """(passed, failed) with mapf_splice imported from ``copy``."""
    scratch = copy / f"tmp-{abs(hash(files))}"
    scratch.mkdir()
    env = os.environ | {
        "PYTHONPATH": str(copy / "src"),
        "MAPF_STUDY_KERNEL": str(copy),
        "TMPDIR": str(scratch),
        "PYTHONDONTWRITEBYTECODE": "1",
    }
    where = subprocess.run(
        [sys.executable, "-c", "import mapf_splice; print(mapf_splice.__file__)"],
        env=env,
        capture_output=True,
        text=True,
        cwd=ROOT,
    ).stdout
    if not where.startswith(str(copy)):
        raise RuntimeError(f"would test {where!r} instead of the copy")
    out = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", *files],
        env=env,
        capture_output=True,
        text=True,
        cwd=ROOT,
        timeout=300,
    ).stdout
    found = {k: int(n) for n, k in re.findall(r"(\d+) (passed|failed)", out)}
    if not found:
        raise RuntimeError(out[-2000:])
    return found.get("passed", 0), found.get("failed", 0)


def main() -> int:
    copies = {}
    for name in ("before", "after"):
        copy = copies[name] = CACHE / "patch-check" / name
        shutil.rmtree(copy, ignore_errors=True)
        for folder in ("src/mapf_splice", "schemas"):
            shutil.copytree(
                BASELINE / folder,
                copy / folder,
                ignore=shutil.ignore_patterns("__pycache__"),
            )
    for patch in sorted((HERE / "patches").glob("*.patch")):
        subprocess.run(
            ["patch", "-p1", "-s", "-i", str(patch)], check=True, cwd=copies["after"]
        )
    regression = str(HERE / "tests/stall_regression.py")
    # Browser and media tests do not touch the kernel.
    existing = [
        str(p)
        for p in sorted((BASELINE / "tests").glob("test_*.py"))
        if not re.search(r"browser|media|capture|playwright", p.name)
    ]
    jobs = {
        (n, s): (copies[n], *f)
        for n in copies
        for s, f in (("regression", [regression]), ("existing", existing))
    }
    with ThreadPoolExecutor(4) as threads:
        got = dict(
            zip(jobs, threads.map(lambda j: suite(*j), jobs.values()), strict=True)
        )
    for (name, kind), (passed, failed) in got.items():
        print(f"{name:7} {kind:11} {passed} passed, {failed} failed")
    # The reset path already works today; only the terminal stall does not.
    ok = (
        got["before", "regression"] == (1, 1)
        and got["after", "regression"] == (2, 0)
        and got["before", "existing"] == got["after", "existing"]
        and got["after", "existing"][1] == 0
    )
    print("as expected" if ok else "NOT as expected")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
