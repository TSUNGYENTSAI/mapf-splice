"""Solvers and ADG compilation behind the project's ``ScopedMapfProblem`` interface.

``solve_pibt``    the v0.1 adapter, unchanged.  Fast, but incomplete: station spurs
                  and single lanes defeat it.
``solve_keeper``  one robot to its goal, the others anywhere.  Complete for its
                  question as long as the node limit is not reached.

Every solution must pass the production validator and compile to an acyclic ADG,
so a solver bug cannot reach the runtime.

``compile_group`` drops one rule of ``adg.compile_adg``: a robot may cross its own
goal and come back.  Station spurs force this, because the drop-off D4 lies on the
only way out of P4.  A phase ends when the *plan* is complete, never because the
robot touches the goal, so nothing at run time depends on that rule.  On every
solution both accept, the two compilers must agree (tests/test_solvers.py).
"""

from __future__ import annotations

import heapq
from collections import deque
from collections.abc import Callable

import baseline  # noqa: F401  (first: selects the kernel)

from mapf_splice.adg import MapfSolutionError, _assert_acyclic
from mapf_splice.domain import Action, ActionKind, ActionRef, Cell, Plan
from mapf_splice.mapf_pibt import solve as pibt
from mapf_splice.recovery import (
    RecoveryPlanningFailure,
    RecoveryValidationError,
    ScopedMapfProblem,
    ScopedMapfSolution,
    validate_synchronized_solution,
)

MOVES = ((1, 0), (0, -1), (0, 1), (-1, 0))
Solver = Callable[[ScopedMapfProblem], ScopedMapfSolution | None]


def neighbours(cell: Cell, warehouse) -> list[Cell]:
    near = (Cell(cell.row + dr, cell.col + dc) for dr, dc in MOVES)
    return [c for c in near if warehouse.is_traversable(c)]


def distances(goal: Cell, warehouse) -> dict[Cell, int]:
    found, queue = {goal: 0}, deque([goal])
    while queue:
        cell = queue.popleft()
        for near in neighbours(cell, warehouse):
            if near not in found:
                found[near] = found[cell] + 1
                queue.append(near)
    return found


def compile_group(paths, *, plan_versions, task_ids) -> dict[str, Plan]:
    """Validated synchronized paths -> plans with minimal cross-robot ordering."""
    plans, everything = {}, {}
    length = {
        r: max((t + 1 for t in range(len(p) - 1) if p[t] != p[t + 1]), default=0)
        for r, p in paths.items()
    }
    for r, path in sorted(paths.items()):
        actions = []
        for i in range(length[r]):
            start, end = path[i], path[i + 1]
            needs = {ActionRef(r, plan_versions[r], i - 1)} if i else set()
            # Enter a cell only after its most recent visitor has left it.
            last = (
                next(
                    (
                        (q, t)
                        for t in range(i, -1, -1)
                        for q in sorted(paths)
                        if paths[q][t] == end
                    ),
                    None,
                )
                if start != end
                else None
            )
            if last is not None and last[0] != r:
                q, t = last
                if t >= length[q]:
                    raise MapfSolutionError(f"{r} enters a cell {q} never leaves")
                needs.add(ActionRef(q, plan_versions[q], t))
            action = Action(
                ActionRef(r, plan_versions[r], i),
                ActionKind.WAIT if start == end else ActionKind.MOVE,
                start,
                end,
                1,
                tuple(sorted(needs)),
            )
            actions.append(action)
            everything[action.ref] = action
        plans[r] = Plan(r, plan_versions[r], task_ids[r], path[-1], tuple(actions))
    _assert_acyclic(everything)
    return plans


def usable(problem: ScopedMapfProblem, solution: ScopedMapfSolution) -> bool:
    try:
        validate_synchronized_solution(solution, problem=problem)
        compile_group(
            solution.paths,
            plan_versions=dict.fromkeys(solution.robot_ids, 1),
            task_ids=dict.fromkeys(solution.robot_ids, "check"),
        )
    except (RecoveryValidationError, MapfSolutionError):
        return False
    return True


def synchronize(ids, paths: dict[str, list[Cell]]) -> ScopedMapfSolution:
    span = max(len(p) for p in paths.values())
    return ScopedMapfSolution(
        tuple(ids),
        {r: tuple(p) + (p[-1],) * (span - len(p)) for r, p in paths.items()},
        span - 1,
    )


def solve_pibt(problem: ScopedMapfProblem) -> ScopedMapfSolution | None:
    result = pibt(problem)
    if isinstance(result, RecoveryPlanningFailure) or not usable(problem, result):
        return None
    return result


def solve_keeper(
    starts: dict[str, Cell], keeper: str, goal: Cell, warehouse, max_nodes: int = 6_000
):
    """Bring one robot to its goal; the others may end up anywhere.

    Best-first search over positions, one robot moving at a time.  Returns
    (solution, exhausted): without a solution, ``exhausted`` tells whether every
    reachable arrangement was visited, which proves that there is none.
    """
    ids = tuple(sorted(starts))
    k, to_goal = ids.index(keeper), distances(goal, warehouse)
    first = tuple(starts[r] for r in ids)
    if first[k] not in to_goal or not warehouse.is_traversable(goal):
        return None, True
    # One shortest way from every cell; robots standing on it have to be moved.
    way: dict[Cell, frozenset[Cell]] = {goal: frozenset()}
    for cell in sorted(to_goal, key=to_goal.get):
        if cell != goal:
            step = min(neighbours(cell, warehouse), key=to_goal.get)
            way[cell] = way[step] | {step}

    def remaining(at) -> int:
        return 2 * to_goal[at[k]] + 3 * sum(c in way[at[k]] for c in at)

    heap, cost, parent, serial = [(0, 0, first)], {first: 0}, {first: None}, 0
    visited = set()
    while heap:
        _, _, at = heapq.heappop(heap)
        if at in visited:
            continue
        visited.add(at)
        if at[k] == goal:
            moves = []
            while parent[at] is not None:
                at, move = parent[at]
                moves.append(move)
            return _pack(ids, first, moves[::-1]), False
        if len(visited) >= max_nodes:
            return None, False
        for i, cell in enumerate(at):
            for near in neighbours(cell, warehouse):
                if near in at:
                    continue
                then = (*at[:i], near, *at[i + 1 :])
                if cost[at] + 1 < cost.get(then, 1 << 30):
                    cost[then] = cost[at] + 1
                    parent[then] = (at, (i, near))
                    serial += 1
                    heapq.heappush(heap, (cost[then] + remaining(then), serial, then))
    return None, True


def _pack(ids, first, moves) -> ScopedMapfSolution:
    """One move at a time -> as early as the visiting order of the cells allows."""
    ready = [0] * len(ids)  # step after which the robot has finished its last move
    freed: dict[Cell, int] = {}
    steps: list[list[tuple[int, Cell]]] = [[] for _ in ids]
    at = list(first)
    for i, cell in moves:
        when = max(ready[i], freed.get(cell, 0)) + 1
        steps[i].append((when, cell))
        freed[at[i]] = max(freed.get(at[i], 0), when)
        at[i], ready[i] = cell, when
    paths = {}
    for i, r in enumerate(ids):
        path = [first[i]]
        for when, cell in steps[i]:
            path += [path[-1]] * (when - len(path)) + [cell]
        paths[r] = path
    return synchronize(ids, paths)


PORTFOLIOS: dict[str, tuple[tuple[str, Solver], ...]] = {
    "pibt": (("pibt", solve_pibt),),
    "none": (),  # only solve_keeper
}
