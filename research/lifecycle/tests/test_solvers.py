"""The relaxed compiler agrees with the production one wherever both apply."""

import random
from pathlib import Path

import pytest
from solvers import compile_group, solve_pibt

from mapf_splice.adg import MapfSolutionError, compile_adg
from mapf_splice.domain import Cell
from mapf_splice.recovery import ScopedMapfProblem
from mapf_splice.scenario import load_scenario

SCENARIO = load_scenario(Path("scenarios/compact-four-robot/scenario.json"))
GROUND = SCENARIO.warehouse_map


def solutions(count: int):
    rng = random.Random(5)
    # Mostly around P4, whose only way out leads through D4.
    cells = [*SCENARIO.stations.values(), *(Cell(r, 4) for r in range(9, 14))]
    while count:
        size = rng.choice((2, 3, 4))
        ids = tuple(f"R{i}" for i in range(1, size + 1))
        starts, goals = rng.sample(cells, size), rng.sample(cells, size)
        found = solve_pibt(ScopedMapfProblem(
            ids, dict(zip(ids, starts, strict=True)),
            dict(zip(ids, goals, strict=True)), GROUND, 128, 0))
        if found is not None:
            count -= 1
            yield found.paths


def test_compilers_agree_and_only_the_goal_rule_differs() -> None:
    same = relaxed = 0
    for paths in solutions(120):
        given = {"plan_versions": dict.fromkeys(paths, 3),
                 "task_ids": dict.fromkeys(paths, "T")}
        ours = compile_group(paths, **given)
        try:
            theirs = compile_adg(paths, **given)
        except MapfSolutionError:
            relaxed += 1
            crossed = [r for r, p in paths.items()
                       if any(a == p[-1] != b for a, b in zip(p, p[1:], strict=False))]
            assert crossed  # the only reason for a difference
            continue
        assert ours == theirs
        same += 1
    assert same > 60 and relaxed > 0


def test_production_rule_rejects_a_path_through_the_own_goal() -> None:
    d4, p4 = SCENARIO.stations["D4"], SCENARIO.stations["P4"]
    between = type(d4)(13, 4)
    paths = {"R1": (d4, between, p4, between, d4, d4)}
    paths["R2"] = (SCENARIO.stations["P1"],) * len(paths["R1"])
    given = {"plan_versions": {"R1": 1, "R2": 1}, "task_ids": {"R1": "a", "R2": "b"}}
    assert len(compile_group(paths, **given)["R1"].actions) == 4
    with pytest.raises(MapfSolutionError):
        compile_adg(paths, **given)
