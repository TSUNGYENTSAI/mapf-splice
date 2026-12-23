import tomllib
from pathlib import Path

import mapf_splice


def test_package_and_project_agree_on_the_version() -> None:
    project = tomllib.loads((Path(__file__).parents[1] / "pyproject.toml").read_text())
    assert mapf_splice.__version__ == project["project"]["version"]
