"""Bring one robot to its goal while the others make room.

The fallback when the whole group cannot reach its goals together, for example
because two robots want the same station or the lanes are too narrow. It answers a
smaller question than MAPF, but its answers always finish somebody's task phase.
"""

from __future__ import annotations

from collections.abc import Mapping
from heapq import heappop, heappush

from mapf_splice.domain import Cell
from mapf_splice.recovery import ScopedMapfSolution
from mapf_splice.routing import distances_to, neighbors
from mapf_splice.scenario import WarehouseMap

MAX_ARRANGEMENTS = 6_000

Arrangement = tuple[Cell, ...]
Move = tuple[int, Cell]


def solve(
    starts: Mapping[str, Cell],
    keeper: str,
    goal: Cell,
    warehouse_map: WarehouseMap,
    *,
    max_arrangements: int = MAX_ARRANGEMENTS,
) -> tuple[ScopedMapfSolution | None, bool]:
    """Best-first search over arrangements, one robot moving at a time.

    Returns ``(solution, exhausted)``. Without a solution, ``exhausted`` says that
    every reachable arrangement was visited, which proves that there is none.
    """
    is_traversable = warehouse_map.is_traversable
    ids = tuple(sorted(starts))
    first = tuple(starts[robot_id] for robot_id in ids)
    keeper_index = ids.index(keeper)
    distance = distances_to(goal, is_traversable=is_traversable)
    if first[keeper_index] not in distance or not is_traversable(goal):
        return None, True

    # One shortest way from every cell. Robots standing on it have to be moved.
    way: dict[Cell, frozenset[Cell]] = {goal: frozenset()}
    for cell in sorted(distance, key=distance.__getitem__):
        if cell != goal:
            step = min(neighbors(cell, is_traversable), key=distance.__getitem__)
            way[cell] = way[step] | {step}

    def estimate(at: Arrangement) -> int:
        position = at[keeper_index]
        in_the_way = sum(cell in way[position] for cell in at)
        return 2 * distance[position] + 3 * in_the_way

    frontier: list[tuple[int, int, Arrangement]] = [(0, 0, first)]
    cost = {first: 0}
    reached_by: dict[Arrangement, tuple[Arrangement, Move]] = {}
    visited: set[Arrangement] = set()
    serial = 0
    while frontier:
        _, _, at = heappop(frontier)
        if at in visited:
            continue
        visited.add(at)
        if at[keeper_index] == goal:
            moves: list[Move] = []
            while at != first:
                at, move = reached_by[at]
                moves.append(move)
            return _synchronize(ids, first, moves[::-1]), False
        if len(visited) >= max_arrangements:
            return None, False
        for index, cell in enumerate(at):
            for near in neighbors(cell, is_traversable):
                if near in at:
                    continue
                then = (*at[:index], near, *at[index + 1 :])
                if cost[at] + 1 < cost.get(then, 1 << 30):
                    cost[then] = cost[at] + 1
                    reached_by[then] = (at, (index, near))
                    serial += 1
                    heappush(frontier, (cost[then] + estimate(then), serial, then))
    return None, True


def _synchronize(
    ids: tuple[str, ...], first: Arrangement, moves: list[Move]
) -> ScopedMapfSolution:
    """Let every move start as early as the visiting order of the cells allows."""
    at = list(first)
    paths = [[cell] for cell in first]
    freed: dict[Cell, int] = {}  # timestep at which the last visitor was gone
    for index, cell in moves:
        path = paths[index]
        arrival = max(len(path) - 1, freed.get(cell, 0)) + 1
        path += [path[-1]] * (arrival - len(path)) + [cell]
        freed[at[index]] = max(freed.get(at[index], 0), arrival)
        at[index] = cell
    length = max(len(path) for path in paths)
    return ScopedMapfSolution(
        robot_ids=ids,
        paths={
            robot_id: tuple(path) + (path[-1],) * (length - len(path))
            for robot_id, path in zip(ids, paths, strict=True)
        },
        makespan=length - 1,
    )
