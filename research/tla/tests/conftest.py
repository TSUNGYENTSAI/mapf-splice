import sys
from pathlib import Path

import pytest

pytest.importorskip("numpy")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import baseline  # noqa: E402,F401  (selects the v0.1.0 kernel)
