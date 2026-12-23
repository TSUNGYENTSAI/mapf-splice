"""Local runner for the TLA+ study.

    uv run --frozen python research/tla/run.py setup   # once: pinned JRE + TLC
    uv run --frozen python research/tla/run.py quick   # core TLC runs + study tests
    uv run --frozen python research/tla/run.py all     # everything in this study
    uv run --frozen python research/tla/run.py tlc     # only the full TLC matrix

A run is only green when every experiment ends exactly as declared in
experiments.py.  A different violated property, an unexpected pass, a timeout, a
parse error or a tool crash are reported as separate failures.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from experiments import EXPERIMENTS, PASS, Experiment

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
SPECS = HERE / "specs"
CONFIGS = SPECS / "cfg"
RESULTS = HERE / "results"
# counterexamples that tests/ replays on the simulator without Java; they run with
# one TLC worker and a fixed fingerprint so that the trace never changes
KEPT_TRACES = ("L-hero-next", "L-hero-shuttle")
CACHE = Path(os.environ.get("MAPF_TLA_CACHE", ROOT / ".cache" / "mapf-splice-tla"))

JAR_URL = "https://github.com/tlaplus/tlaplus/releases/download/v1.8.0/tla2tools.jar"
JAR_SHA = "b6cd3c359d6b9f5ee8af6699fb8e0e87606cbbff644954fbe79fd8f4b68da6f7"
JRE_URL = (
    "https://github.com/adoptium/temurin21-binaries/releases/download/"
    "jdk-21.0.13.1%2B2/OpenJDK21U-jre_x64_linux_hotspot_21.0.13.1_2.tar.gz"
)
JRE_SHA = "18f44fab9065217f3ba61d0eef8a7b5f3c3713aa7293001b0d4ac10ede3850f0"


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def fetch(url: str, digest: str, target: Path) -> None:
    if target.exists() and sha256(target) == digest:
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    print(f"downloading {url}")
    partial = target.with_suffix(".partial")
    urllib.request.urlretrieve(url, partial)
    if sha256(partial) != digest:
        partial.unlink()
        raise SystemExit(f"checksum mismatch for {url}")
    partial.replace(target)


def find_java() -> str | None:
    """Prefer an explicit or installed Java 11+, then the cached JRE."""
    for candidate in (
        os.environ.get("TLA_JAVA"),
        shutil.which("java"),
        str(CACHE / "jre" / "bin" / "java"),
    ):
        if not candidate or not Path(candidate).exists():
            continue
        probe = subprocess.run([candidate, "-version"], capture_output=True, text=True)
        match = re.search(r'version "(\d+)', probe.stderr)
        if match and int(match.group(1)) >= 11:
            return candidate
    return None


def setup() -> None:
    fetch(JAR_URL, JAR_SHA, CACHE / "tla2tools.jar")
    if find_java() is None:
        if platform.system() != "Linux" or platform.machine() != "x86_64":
            raise SystemExit("install Java 11+ or set TLA_JAVA; no JRE is pinned here")
        archive = CACHE / "dl" / "jre.tgz"
        fetch(JRE_URL, JRE_SHA, archive)
        with tarfile.open(archive) as tar:
            tar.extractall(CACHE / "jre-unpack", filter="data")
        unpacked = next((CACHE / "jre-unpack").iterdir())
        shutil.rmtree(CACHE / "jre", ignore_errors=True)
        unpacked.replace(CACHE / "jre")
        (CACHE / "jre-unpack").rmdir()
    print("java:", find_java())
    print("tlc :", CACHE / "tla2tools.jar")


def write_configs() -> None:
    CONFIGS.mkdir(parents=True, exist_ok=True)
    wanted = {f"{e.id}.cfg": e.cfg() for e in EXPERIMENTS}
    for old in CONFIGS.glob("*.cfg"):
        if old.name not in wanted:
            old.unlink()
    for name, text in wanted.items():
        (CONFIGS / name).write_text(text, encoding="utf-8")


STATS = re.compile(r"([\d,]+) states generated, ([\d,]+) distinct states found, "
                   r"([\d,]+) states left on queue")
DEPTH = re.compile(r"depth of the complete state graph search is (\d+)")
VIOLATED = re.compile(
    r"(?:Invariant|Action property|Temporal property|Property) (\S+)"
    r" (?:is|was) violated"
)


def classify(exp: Experiment, code: int | None, text: str) -> tuple[str, str | None]:
    """Return (status, violated property).  Status "ok" means as declared."""
    if code is None:
        return "TIMEOUT", None
    violated = VIOLATED.search(text)
    name = violated.group(1) if violated else None
    if name is None and "Deadlock reached" in text:
        name = "<deadlock>"
    complete = (
        code == 0
        and "Model checking completed. No error has been found." in text
        and (m := STATS.findall(text))
        and m[-1][2] == "0"
    )
    if complete:
        return ("ok" if exp.expect == PASS else "UNEXPECTED_PASS"), None
    if name is not None and code in (11, 12, 13):
        return ("ok" if exp.expect == name else "WRONG_VIOLATION"), name
    return "TOOL_ERROR", None


def execute(exp: Experiment, java: str, workers: int, keep: Path) -> dict:
    if exp.id in KEPT_TRACES:
        workers = 1
    (CACHE / "states").mkdir(parents=True, exist_ok=True)
    (CACHE / "tmp").mkdir(parents=True, exist_ok=True)
    meta = Path(tempfile.mkdtemp(dir=CACHE / "states"))
    trace = keep / f"{exp.id}.json"
    trace.unlink(missing_ok=True)
    command = [
        java, "-Xmx3g", "-XX:+UseParallelGC", "-XX:ParallelGCThreads=2",
        f"-Djava.io.tmpdir={CACHE / 'tmp'}",
        "-cp", str(CACHE / "tla2tools.jar"), "tlc2.TLC",
        "-workers", str(workers), "-noGenerateSpecTE", "-metadir", str(meta),
        *(("-fp", "0", "-seed", "0") if exp.id in KEPT_TRACES else ()),
        "-dumpTrace", "json", str(trace),
        "-config", f"cfg/{exp.id}.cfg", exp.module,
    ]
    began = time.monotonic()
    try:
        done = subprocess.run(command, cwd=SPECS, capture_output=True, text=True,
                              timeout=exp.timeout)
        code, text = done.returncode, done.stdout + done.stderr
    except subprocess.TimeoutExpired as error:
        code, text = None, (error.stdout or b"").decode(errors="replace")
    finally:
        shutil.rmtree(meta, ignore_errors=True)
    elapsed = time.monotonic() - began
    status, violated = classify(exp, code, text)
    (keep / f"{exp.id}.log").write_text(text, encoding="utf-8")
    stats = STATS.findall(text)
    depth = DEPTH.findall(text)
    states = re.findall(r"^State (\d+):", text, re.M)
    return {
        "id": exp.id,
        "group": exp.group,
        "expect": exp.expect,
        "status": status,
        "violated": violated,
        "complete_search": status == "ok" and exp.expect == PASS,
        "generated": int(stats[-1][0].replace(",", "")) if stats else None,
        "distinct": int(stats[-1][1].replace(",", "")) if stats else None,
        "depth": int(depth[-1]) if depth else None,
        "trace_length": int(states[-1]) if states else None,
        "seconds": round(elapsed, 1),
        "exit_code": code,
        "note": exp.note,
    }


def slim_trace(path: Path) -> str:
    """Keep TLC's states; an action becomes [source, name, target] state numbers."""
    data = json.loads(path.read_text(encoding="utf-8"))["counterexample"]
    actions = [[a[0][0], a[1]["name"], a[2][0]] for a in data["action"]]
    return json.dumps(
        {"state": [state for _, state in data["state"]], "action": actions},
        separators=(",", ":"),
    ) + "\n"


def tool_versions(java: str) -> dict[str, str]:
    version = subprocess.run([java, "-version"], capture_output=True, text=True).stderr
    return {
        "java": version.splitlines()[0],
        "tla2tools_sha256": sha256(CACHE / "tla2tools.jar"),
        "tla2tools_release": "v1.8.0",
    }


def run(selected: list[Experiment], jobs: int, workers: int, label: str) -> int:
    java, jar = find_java(), CACHE / "tla2tools.jar"
    if java is None or not jar.exists() or sha256(jar) != JAR_SHA:
        raise SystemExit("tools missing or wrong checksum: run `run.py setup` first")
    write_configs()
    keep = CACHE / "logs"
    keep.mkdir(parents=True, exist_ok=True)
    began = time.monotonic()
    rows = []
    with ThreadPoolExecutor(jobs) as pool:
        ordered = sorted(selected, key=lambda e: not e.heavy)
        for row in pool.map(
            lambda e: execute(e, java, workers * (2 if e.heavy else 1), keep), ordered
        ):
            rows.append(row)
            outcome = row["violated"] or ("pass" if row["complete_search"] else "-")
            print(f"{row['status']:<16}{row['group']:<11}{row['id']:<36}"
                  f"{outcome:<34}{row['distinct'] or '-':>9} {row['seconds']:>6}s",
                  flush=True)
    wall = round(time.monotonic() - began, 1)
    bad = [row for row in rows if row["status"] != "ok"]
    print(f"\n{len(rows) - len(bad)}/{len(rows)} as declared, wall time {wall}s,"
          f" logs in {keep}")
    if label and not bad:
        (RESULTS / "traces").mkdir(parents=True, exist_ok=True)
        for name in KEPT_TRACES:
            (RESULTS / "traces" / f"{name}.json").write_text(
                slim_trace(keep / f"{name}.json"), encoding="utf-8")
    if label:
        RESULTS.mkdir(exist_ok=True)
        payload = {"tools": tool_versions(java), "jobs": jobs, "workers": workers,
                   "wall_seconds": wall, "experiments": rows}
        (RESULTS / f"{label}.json").write_text(
            json.dumps(payload, indent=1) + "\n", encoding="utf-8")
    if label == "all":
        write_report()
    return 1 if bad else 0


def write_report() -> None:
    """results/RESULTS.md: every number of the last full matrix, unedited."""
    data = json.loads((RESULTS / "all.json").read_text(encoding="utf-8"))
    lines = [
        "# TLC results",
        "",
        "Generated by `run.py` from `all.json`; do not edit.",
        "",
        f"- Tools: tla2tools {data['tools']['tla2tools_release']}, "
        f"{data['tools']['java']}",
        f"- Wall time {data['wall_seconds']} s with {data['jobs']} parallel jobs, "
        f"{data['workers']} workers each (twice that for the two largest)",
        "- One run: `uv run --frozen python research/tla/run.py only <id>`; its log"
        " and trace go to `.cache/mapf-splice-tla/logs/<id>.{log,json}`",
        "- `complete`: the whole finite state space was searched. A violated safety"
        " property stops the search, so those counts are partial and vary between"
        " runs. Temporal properties are checked on the finished graph.",
        "- `trace` is the number of states in the counterexample.",
        "",
        "| Group | Id | Expected = observed | Generated | Distinct | Depth | Trace"
        " | s | What it checks |",
        "|---|---|---|---:|---:|---:|---:|---:|---|",
    ]
    order = ("baseline", "progress", "mutation", "survivor", "robustness", "probe")
    for r in sorted(data["experiments"], key=lambda r: order.index(r["group"])):
        seen = "complete, no violation" if r["complete_search"] else r["violated"]
        if r["status"] != "ok":
            seen = f"**{r['status']}** ({r['violated']}, expected {r['expect']})"
        lines.append(
            f"| {r['group']} | `{r['id']}` | {seen} | {r['generated']} | "
            f"{r['distinct']} | {r['depth']} | {r['trace_length'] or ''} | "
            f"{r['seconds']} | {r['note']} |"
        )
    (RESULTS / "RESULTS.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def python_step(arguments: tuple[str, ...]) -> int:
    (CACHE / "tmp").mkdir(parents=True, exist_ok=True)
    began = time.monotonic()
    done = subprocess.run(
        [sys.executable, *arguments], cwd=ROOT, capture_output=True, text=True,
        env=os.environ | {"TMPDIR": str(CACHE / "tmp")},
    )
    lines = done.stdout.strip().splitlines()
    print(f"{'ok' if done.returncode == 0 else 'FAILED':<16}{' '.join(arguments)}"
          f"  [{time.monotonic() - began:.1f}s]"
          + (f"  {lines[-1]}" if "pytest" in arguments and lines else ""), flush=True)
    if done.returncode:
        print(done.stdout[-3000:], done.stderr[-2000:], sep="\n")
    return done.returncode


def python_checks(everything: bool) -> int:
    here = HERE.relative_to(ROOT)
    together = [("-m", "pytest", "-q", "-p", "no:cacheprovider", f"{here}/tests")]
    if everything:
        together += [(f"{here}/python_evidence.py", name)
                     for name in ("starvation", "sweep", "conformance")]
    print()
    with ThreadPoolExecutor(2) as pool:
        codes = list(pool.map(python_step, together))
    if everything:
        codes.append(python_step((f"{here}/python_mutants.py",)))
    return int(any(codes))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("setup", "configs", "quick", "all",
                                            "tlc", "only"))
    parser.add_argument("ids", nargs="*", help="experiment ids for `only`")
    parser.add_argument("--jobs", type=int, default=min(6, (os.cpu_count() or 2) // 2))
    parser.add_argument("--workers", type=int, default=2)
    args = parser.parse_args()
    if args.command == "setup":
        setup()
        return 0
    if args.command == "configs":
        write_configs()
        return 0
    if args.command == "only":
        known = {e.id for e in EXPERIMENTS}
        if not args.ids or not set(args.ids) <= known:
            raise SystemExit("unknown ids; choose from:\n" + "\n".join(sorted(known)))
        chosen = [e for e in EXPERIMENTS if e.id in args.ids]
        return run(chosen, args.jobs, args.workers, "")
    quick = args.command == "quick"
    chosen = [e for e in EXPERIMENTS if e.quick or not quick]
    failed = run(chosen, args.jobs, args.workers, "quick" if quick else "all")
    if args.command != "tlc":
        failed |= python_checks(everything=not quick)
    return failed


if __name__ == "__main__":
    sys.exit(main())
