from __future__ import annotations

import argparse
import tarfile
import tomllib
import zipfile
from pathlib import Path

ROOT = Path(__file__).parents[1]


def _single(directory: Path, pattern: str) -> Path:
    matches = sorted(directory.glob(pattern))
    if len(matches) != 1:
        raise SystemExit(
            f"expected exactly one {pattern} in {directory}, found {len(matches)}"
        )
    return matches[0]


def _missing(names: set[str], required_suffixes: tuple[str, ...]) -> list[str]:
    return [
        suffix
        for suffix in required_suffixes
        if not any(name.endswith(suffix) for name in names)
    ]


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Verify that MAPF Splice release artifacts are self-consistent."
    )
    parser.add_argument(
        "dist", type=Path, help="Directory containing one wheel and sdist"
    )
    args = parser.parse_args()

    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))[
        "project"
    ]
    version = project["version"]
    wheel = _single(args.dist, "*.whl")
    sdist = _single(args.dist, "*.tar.gz")

    with zipfile.ZipFile(wheel) as archive:
        wheel_names = set(archive.namelist())
        metadata_path = f"mapf_splice-{version}.dist-info/METADATA"
        if metadata_path not in wheel_names:
            raise SystemExit(f"wheel is missing {metadata_path}")
        metadata = archive.read(metadata_path).decode()
    wheel_missing = _missing(
        wheel_names,
        (
            "mapf_splice/schemas/scenario.v0.1.schema.json",
            "mapf_splice/schemas/simulation-run.v0.2.schema.json",
            "mapf_splice/web_inspector/index.html",
            "mapf_splice/_vendor/pypibt/LICENSE",
            "mapf_splice/_vendor/pypibt/PROVENANCE.md",
            f"mapf_splice-{version}.dist-info/licenses/LICENSE",
        ),
    )
    if wheel_missing:
        raise SystemExit(f"wheel is missing required files: {wheel_missing}")
    for field in (
        "Name: mapf-splice",
        f"Version: {version}",
        "Classifier: License :: OSI Approved :: Apache Software License",
    ):
        if field not in metadata:
            raise SystemExit(f"wheel metadata is missing {field!r}")

    with tarfile.open(sdist, "r:gz") as archive:
        sdist_names = set(archive.getnames())
    sdist_missing = _missing(
        sdist_names,
        (
            "/CHANGELOG.md",
            "/README.md",
            "/THIRD_PARTY_NOTICES.md",
            "/schemas/scenario.v0.1.schema.json",
            "/scenarios/compact-three-robot/scenario.json",
            "/validation/lifelong/three-robot-k3.json",
        ),
    )
    if sdist_missing:
        raise SystemExit(f"sdist is missing required files: {sdist_missing}")

    print(f"verified {wheel.name} and {sdist.name}")


if __name__ == "__main__":
    main()
