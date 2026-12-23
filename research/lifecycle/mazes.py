"""Random small warehouses: a maze with some extra loops and stations anywhere.

Nobody chose these maps, which is their point.  Lanes are one cell wide, stations lie
in the lanes, so parked robots block them.  Some instances may be impossible.
"""

from __future__ import annotations

import json
import random
from pathlib import Path

TEMPLATE = Path(__file__).resolve().parent / "scenarios/passing-bay/scenario.json"


def maze(rng: random.Random) -> list[list[str]]:
    height, width = rng.choice((7, 9, 11)), rng.choice((9, 11, 13, 15))
    grid = [["#"] * width for _ in range(height)]
    stack = [(1, 1)]
    grid[1][1] = "."
    while stack:
        r, c = stack[-1]
        ways = [
            (r + a, c + b)
            for a, b in ((2, 0), (-2, 0), (0, 2), (0, -2))
            if 0 < r + a < height and 0 < c + b < width and grid[r + a][c + b] == "#"
        ]
        if not ways:
            stack.pop()
            continue
        nr, nc = rng.choice(ways)
        grid[(r + nr) // 2][(c + nc) // 2] = grid[nr][nc] = "."
        stack.append((nr, nc))
    loops = rng.uniform(0.1, 0.6)
    for r in range(1, height - 1):
        for c in range(1, width - 1):
            if grid[r][c] == "#" and (r + c) % 2 and rng.random() < loops:
                grid[r][c] = "."
    return grid


def write(folder: Path, seed: int) -> Path:
    """Create the scenario files for one seed and return the scenario path."""
    path = folder / f"maze-{seed}" / "scenario.json"
    if path.exists():
        return path
    rng = random.Random(seed)
    grid = maze(rng)
    floor = [
        (r, c) for r, row in enumerate(grid) for c, x in enumerate(row) if x == "."
    ]
    robots = rng.randint(3, 6)
    cells = rng.sample(floor, robots + 4)
    data = json.loads(TEMPLATE.read_text(encoding="utf-8"))
    data["id"] = f"maze-{seed}"
    names = [f"P{i}" for i in range(1, robots + 1)] + [f"D{i}" for i in range(1, 5)]
    for name, (r, c) in zip(names, cells, strict=True):
        grid[r][c] = name[0]
    data["stations"] = [
        {
            "id": n,
            "kind": "handoff" if n[0] == "P" else "delivery",
            "cell": {"row": r, "col": c},
        }
        for n, (r, c) in zip(names, cells, strict=True)
    ]
    data["fleet"]["robots"] = [
        {"id": f"R{i}", "start_station_id": f"P{i}", "initial_payload": "empty"}
        for i in range(1, robots + 1)
    ]
    data["task_stream"]["initial_tasks"] = [
        {
            "id": f"T{i}",
            "release_tick": 0,
            "pickup_station_id": f"P{i}",
            "delivery_station_id": rng.choice(names[robots:]),
        }
        for i in range(1, robots + 1)
    ]
    generator = data["task_stream"]["generator"]
    generator["pickup_station_ids"] = names[:robots]
    generator["delivery_station_ids"] = names[robots:]
    path.parent.mkdir(parents=True, exist_ok=True)
    (path.parent / "map.txt").write_text("\n".join(map("".join, grid)) + "\n")
    path.write_text(json.dumps(data))
    return path
