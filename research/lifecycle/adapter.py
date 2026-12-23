"""Drive the unchanged kernel by events instead of a tick countdown.

The simulator normally knows when an action ends.  A fleet manager does not: it
sends a command and later receives reports, possibly late, twice or for a plan that
is long gone.  ``Plant`` owns the physical truth; the kernel only sees reports.

Everything random comes from one seed, so a schedule can be replayed.
"""

from __future__ import annotations

import random
from dataclasses import dataclass, field

from kernel import LifecycleSimulator

from mapf_splice.domain import ActionRef, Cell
from mapf_splice.simulation import DeterministicSimulator


@dataclass
class Plant:
    """Robots that move on command and report over an unreliable channel."""

    seed: int
    duration: tuple[int, int] = (1, 3)  # physical ticks per action
    lateness: tuple[int, int] = (0, 4)  # ticks between arrival and report
    duplicate: float = 0.3  # chance that a report is sent again, much later
    solver: tuple[int, int] = (0, 6)  # ticks until a solver answer arrives
    silent: tuple[str, ...] = ()  # robots whose reports never arrive
    bodies: dict[str, frozenset[Cell]] = field(default_factory=dict)
    _arrivals: list[tuple[int, str, Cell]] = field(default_factory=list)
    _reports: list[tuple[int, int, ActionRef]] = field(default_factory=list)
    _sent: int = 0

    def __post_init__(self) -> None:
        self._rng = random.Random(self.seed)

    def command(self, tick: int, ref: ActionRef, start: Cell, end: Cell) -> None:
        robot = ref.robot_id
        if self.bodies[robot] != {start}:
            raise AssertionError(f"{ref} commanded while the robot is elsewhere")
        self.bodies[robot] = frozenset({start, end})
        arrival = tick + self._rng.randint(*self.duration)
        self._arrivals.append((arrival, robot, end))
        report = arrival + self._rng.randint(*self.lateness)
        copies = [report]
        if self._rng.random() < self.duplicate:
            copies.append(report + self._rng.randint(1, 25))
        if robot not in self.silent:
            for due in copies:
                self._sent += 1
                self._reports.append((due, self._sent, ref))

    def advance(self, tick: int) -> list[ActionRef]:
        """Move the bodies, check them, and return the reports that come in now."""
        for item in [a for a in self._arrivals if a[0] <= tick]:
            self._arrivals.remove(item)
            self.bodies[item[1]] = frozenset({item[2]})
        self.check()
        due = [r for r in self._reports if r[0] <= tick]
        self._reports = [r for r in self._reports if r[0] > tick]
        self._rng.shuffle(due)  # reports of different robots have no order
        return [ref for _, _, ref in due]

    def check(self) -> None:
        """Physical exclusion, independent of anything the kernel believes."""
        owner: dict[Cell, str] = {}
        for robot, cells in self.bodies.items():
            for cell in cells:
                if owner.setdefault(cell, robot) != robot:
                    raise AssertionError(f"{robot} and {owner[cell]} share {cell}")


@dataclass(slots=True)
class EventSimulator(LifecycleSimulator):
    plant: Plant = field(default_factory=lambda: Plant(0))
    accept_any_report: bool = False  # research defect: do not compare the ActionRef

    def attach(self, plant: Plant) -> None:
        plant.bodies = {
            r: frozenset({x.position}) for r, x in self.world.robots.items()
        }
        self.plant = plant

    def _complete_due_actions(self):
        robots, done = self.world.robots, set()
        for ref in self.plant.advance(self.world.tick):
            current = robots[ref.robot_id].active_action_ref
            if current is not None and (current == ref or self.accept_any_report):
                done.add(ref.robot_id)
            else:
                self._note("stale-report", ref=str(ref))
        for r, robot in robots.items():
            if robot.active_action_ref is not None:
                robot.remaining_ticks = 1 if r in done else 2
        return DeterministicSimulator._complete_due_actions(self)

    def _start_actions(self) -> None:
        idle = {r for r, x in self.world.robots.items() if x.active_action_ref is None}
        DeterministicSimulator._start_actions(self)
        for r in sorted(idle):
            ref = self.world.robots[r].active_action_ref
            if ref is not None:
                action = self.world.action(ref)
                self.plant.command(self.world.tick, ref, action.start, action.end)
        self.plant.check()

    def _latency(self) -> int:
        return self.plant._rng.randint(*self.plant.solver)
