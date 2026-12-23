"""Pin this study to the v0.1.0 kernel; see ../tla/baseline.py."""

import runpy
from pathlib import Path

BASELINE = runpy.run_path(
    str(Path(__file__).resolve().parents[1] / "tla" / "baseline.py")
)["BASELINE"]
