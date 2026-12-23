"""Explain every waiting robot without changing anything.

This is the observation-only step: it reads the world of any simulator, the
unmodified v0.1 one included, and never touches controller, plans or ledger.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from kernel import motionless, todo, wait_edges

from mapf_splice.confirm import cyclic_components
from mapf_splice.world import WorldState

Identity = tuple[tuple[str, int], ...]


@dataclass(frozen=True, order=True)
class Wait:
    """``members`` carry plan versions, so a replan makes an old finding stale.

    closed-cycle   every member needs something another member holds
    parked         the chain ends in a robot that has nothing left to do
    transient      the chain ends in a robot that moves or may move
    """

    kind: str
    members: Identity
    end: Identity


def explain(world: WorldState) -> set[Wait]:
    edges = wait_edges(world, world.plans)

    def identity(ids) -> Identity:
        return tuple((r, world.robots[r].plan_version) for r in sorted(ids))

    found = {
        Wait("closed-cycle", identity(c), identity(c)) for c in cyclic_components(edges)
    }
    waiting = {r for r, _ in edges}
    for end in {b for _, b in edges} - waiting:
        chain, grown = {end}, True
        while grown:
            grown = False
            for r, b in edges:
                if b in chain and r not in chain:
                    chain.add(r)
                    grown = True
        plan = world.plans.get(end)
        busy = plan is not None and bool(todo(plan)) and not motionless(world, end)
        kind = "transient" if busy else "parked"
        found.add(Wait(kind, identity(chain - {end}), identity({end})))
    return found


@dataclass
class Observer:
    """Evidence over time.  ``ripe`` is what could be promoted *now*."""

    since: dict[Wait, int] = field(default_factory=dict)
    history: list[tuple[int, str, Wait]] = field(default_factory=list)

    def step(self, world: WorldState) -> None:
        now = explain(world)
        for wait in sorted(set(self.since) - now):
            self.history.append((world.tick, "gone", wait))
            del self.since[wait]
        for wait in sorted(now - set(self.since)):
            self.history.append((world.tick, "new", wait))
            self.since[wait] = world.tick

    def ripe(self, world: WorldState, age: int = 2) -> list[Wait]:
        """Old enough and still true: both are checked again against this world."""
        now = explain(world)
        return [
            w
            for w, tick in sorted(self.since.items())
            if w.kind != "transient" and w in now and world.tick - tick >= age
        ]
