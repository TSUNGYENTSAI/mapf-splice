"""Who is waiting for whom right now, over every plan of the fleet.

Two things can hold a robot: a resource that somebody occupies or has reserved,
and an obligation, i.e. an action of another robot that has to complete first. Both
belong in the same graph. A cycle that mixes them is as dead as one made of
reservations alone.
"""

from __future__ import annotations

from mapf_splice.domain import Action, Plan
from mapf_splice.world import WorldState


def awaited_actions(world: WorldState, plan: Plan) -> tuple[Action, ...]:
    """What the next successful admission of this plan has to contain."""
    ledger, remaining = world.reservations, plan.remaining
    if not ledger.plan_initialized(plan) and not plan.is_coordinated:
        return remaining[: ledger.horizon]  # an ordinary first window is all or none
    held = len(ledger.committed_actions(plan.robot_id, plan.version))
    return remaining[held : held + 1]


def is_waiting(world: WorldState, plan: Plan) -> bool:
    """Wants to move, but neither moves nor holds authority to move."""
    return (
        bool(plan.remaining)
        and world.robots[plan.robot_id].active_action_ref is None
        and not world.reservations.committed_actions(plan.robot_id, plan.version)
    )


def blocking_robots(world: WorldState, action: Action) -> set[str]:
    blockers = {predecessor.robot_id for predecessor in action.obligations}
    for conflict in world.reservations.conflicts_for(
        action, occupied=world.occupied_cells()
    ):
        blockers |= {owner.robot_id for owner in conflict.reserved_by}
        if conflict.occupied_by is not None:
            blockers.add(conflict.occupied_by)
    return blockers


def current_waits(world: WorldState) -> set[tuple[str, str]]:
    """(waiting robot, blocking robot) for every robot that stands still."""
    return {
        (plan.robot_id, blocker)
        for plan in world.plans.values()
        if is_waiting(world, plan)
        for action in awaited_actions(world, plan)
        for blocker in blocking_robots(world, action)
    }
