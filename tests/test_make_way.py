"""The fallback search: one robot arrives, the others make room."""

import pytest

from mapf_splice import make_way
from mapf_splice.domain import Cell
from mapf_splice.recovery import (
    ScopedMapfProblem,
    validate_synchronized_solution,
)
from mapf_splice.scenario import WarehouseMap

BAY = WarehouseMap(("#.##", "...."))


def _solve(starts, keeper, goal, warehouse_map, **options):
    solution, exhausted = make_way.solve(
        starts, keeper, goal, warehouse_map, **options
    )
    if solution is not None:
        # The same independent check that guards every solver output.
        validate_synchronized_solution(
            solution,
            problem=ScopedMapfProblem(
                tuple(sorted(starts)),
                starts,
                {r: path[-1] for r, path in solution.paths.items()},
                warehouse_map,
                256,
                0,
            ),
        )
    return solution, exhausted


def test_the_other_robot_steps_into_the_bay() -> None:
    starts = {"R1": Cell(1, 0), "R2": Cell(1, 2)}
    solution, _ = _solve(starts, "R1", Cell(1, 3), BAY)
    assert solution.paths["R1"][-1] == Cell(1, 3)
    assert Cell(0, 1) in solution.paths["R2"]


@pytest.mark.parametrize("keeper", ["R1", "R2"])
def test_a_corridor_without_a_bay_is_proven_impossible(keeper: str) -> None:
    starts = {"R1": Cell(0, 0), "R2": Cell(0, 2)}
    goal = {"R1": Cell(0, 3), "R2": Cell(0, 0)}[keeper]
    corridor = WarehouseMap(("...",)) if keeper == "R2" else WarehouseMap(("....",))
    solution, exhausted = _solve(starts, keeper, goal, corridor)
    if keeper == "R1":
        # R1 can only arrive at the far end if R2 is not there, and it cannot pass.
        assert solution is None
        assert exhausted is True
    else:
        assert solution is None
        assert exhausted is True


def test_an_interrupted_search_proves_nothing() -> None:
    starts = {"R1": Cell(1, 0), "R2": Cell(1, 2)}
    solution, exhausted = _solve(starts, "R1", Cell(1, 3), BAY, max_arrangements=2)
    assert solution is None
    assert exhausted is False


def test_the_search_is_deterministic() -> None:
    starts = {"R1": Cell(1, 0), "R2": Cell(1, 2)}
    first, _ = _solve(starts, "R1", Cell(1, 3), BAY)
    second, _ = _solve(dict(reversed(starts.items())), "R1", Cell(1, 3), BAY)
    assert first == second
