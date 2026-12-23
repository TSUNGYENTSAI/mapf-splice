"""Pin this study to the kernel it was made with.

The study explains v0.1.0. The checkout has moved on since, partly because of it.
Importing this module first makes `mapf_splice` resolve to a copy of that commit,
here and in every subprocess. It fails loudly if another kernel is loaded already.
"""

import io
import os
import subprocess
import sys
import tarfile
from pathlib import Path

COMMIT = "2baaa7c"
ROOT = Path(__file__).resolve().parents[2]
BASELINE = ROOT / ".cache" / "v0.1-baseline"
# The mutation runs put a changed copy of the same kernel in place of it.
KERNEL = Path(os.environ.get("MAPF_STUDY_KERNEL", BASELINE))

if not (BASELINE / "src" / "mapf_splice").is_dir():
    archive = subprocess.run(
        ["git", "archive", COMMIT], cwd=ROOT, capture_output=True, check=True
    ).stdout
    BASELINE.mkdir(parents=True, exist_ok=True)
    with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
        tar.extractall(BASELINE, filter="data")

_source = str(KERNEL / "src")
if _source not in sys.path:
    sys.path.insert(0, _source)
    _paths = [_source, os.environ.get("PYTHONPATH", "")]
    os.environ["PYTHONPATH"] = os.pathsep.join(filter(None, _paths))

import mapf_splice  # noqa: E402

if not Path(mapf_splice.__file__).is_relative_to(KERNEL):
    raise ImportError(f"expected the v0.1.0 kernel, got {mapf_splice.__file__}")
