"""What has to be remembered between incidents.

An incident only covers one replacement of plans. Everything that decides whether
another one makes sense lives here: which attempts already failed for the same
situation, who made room for whom, and which blocked groups were given up on and why.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Iterable
from dataclasses import dataclass, field
from enum import StrEnum

from mapf_splice.confirm import cyclic_components
from mapf_splice.domain import Cell, Task, TaskStatus
from mapf_splice.recovery import (
    ConfirmedRecoveryIncident,
    RecoveryFailureReason,
    RecoveryPlanningFailure,
    RecoveryProposal,
    build_recovery_proposal,
)
from mapf_splice.routing import RoutePath, distances_to, find_path, neighbors
from mapf_splice.scenario import WarehouseMap
from mapf_splice.tasking import current_phase_goal
from mapf_splice.waiting import current_waits
from mapf_splice.world import WorldState

# Interventions a robot may take part in without finishing a task phase. Once every
# member of a group has used them up, more of the same is not going to help.
MAX_INTERVENTIONS = 12

Scope = tuple[str, ...]
TaskPhase = tuple[str | None, TaskStatus | None]


class EscalationReason(StrEnum):
    # A robot cannot reach its goal even on an empty map.
    GOAL_UNREACHABLE = "goal-unreachable"
    # A robot outside the group that has nothing to do stands in the way.
    BLOCKED_BY_OCCUPANCY = "blocked-by-occupancy"
    # Every arrangement of the group was tried; none lets anybody arrive.
    IMPOSSIBLE = "impossible"
    # The bounded search found nothing, which proves nothing.
    NO_JOINT_PLAN = "no-joint-plan"
    # The group was replanned again and again and nobody finished a task phase.
    NO_NET_PROGRESS = "no-net-progress"


@dataclass(frozen=True, slots=True)
class Escalation:
    """A blocked group that the kernel leaves alone until its situation changes."""

    reason: EscalationReason
    scope: Scope
    blockers: tuple[tuple[str, Cell], ...] = ()


@dataclass(slots=True)
class RecoveryOrchestrator:
    warehouse_map: WarehouseMap | None = None
    station_cells: frozenset[Cell] = frozenset()
    # Send an idle robot that is in the way to a free cell nearby. Switch it off for a
    # fleet in which only the operator may move a robot without a task; the block is
    # then escalated instead.
    relocate_idle_robots: bool = True
    # Ticks an idle robot has to be in the way before anything is done about it.
    patience: int = 2
    escalations: dict[Scope, Escalation] = field(default_factory=dict, init=False)
    _unreported: list[Escalation] = field(default_factory=list, init=False)
    _failed_inputs: dict[Scope, tuple] = field(default_factory=dict, init=False)
    _interventions: dict[str, int] = field(default_factory=dict, init=False)
    # Staged robot -> (robot it made room for, the task phase that one has to
    # finish). Bound to the phase and not to the plan: replanning that robot on its
    # way must not set free the robots that made room for it.
    _staged: dict[str, tuple[str, TaskPhase]] = field(default_factory=dict, init=False)
    _idle_wait: dict[str, int] = field(default_factory=dict, init=False)
    _relocations: int = field(default=0, init=False)

    # -- giving up, explicitly

    def _escalate(self, escalation: Escalation) -> None:
        if self.escalations.get(escalation.scope) != escalation:
            self.escalations[escalation.scope] = escalation
            self._unreported.append(escalation)

    def take_new_escalations(self) -> tuple[Escalation, ...]:
        new, self._unreported = tuple(self._unreported), []
        return new

    def _parked(self, world: WorldState, scope: Iterable[str]) -> dict[Cell, str]:
        """Robots outside the group that want nothing: idle or staged."""
        members = set(scope)
        return {
            robot.position: robot_id
            for robot_id, robot in sorted(world.robots.items())
            if robot_id not in members
            and (robot_id not in world.plans or not world.plans[robot_id].remaining)
        }

    def _planner_inputs(self, world: WorldState, scope: Scope) -> tuple:
        """Everything the planner looks at. Same inputs, same failure: never retry."""
        return (
            tuple(
                (world.robots[robot_id].position, current_phase_goal(world, robot_id))
                for robot_id in scope
            ),
            frozenset(self._parked(world, scope)),
        )

    def _has_no_net_progress(self, scope: Scope) -> bool:
        return all(self._interventions.get(r, 0) >= MAX_INTERVENTIONS for r in scope)

    def is_refused(self, world: WorldState, scope: Scope) -> bool:
        if self._has_no_net_progress(scope):
            self._escalate(Escalation(EscalationReason.NO_NET_PROGRESS, scope))
            return True
        failed = self._failed_inputs.get(scope)
        return failed is not None and failed == self._planner_inputs(world, scope)

    def _diagnose(
        self, world: WorldState, scope: Scope, failure: RecoveryPlanningFailure
    ) -> Escalation:
        """Say what stands in the way, robot by robot and whatever the solver said."""
        if self.warehouse_map is None:
            return Escalation(EscalationReason.NO_JOINT_PLAN, scope)
        open_map = self.warehouse_map.is_traversable
        parked = self._parked(world, scope)
        around_parked = self.warehouse_map.with_closed(parked).is_traversable
        for robot_id in scope:
            start = world.robots[robot_id].position
            goal = current_phase_goal(world, robot_id)
            route = find_path(start, goal, is_traversable=open_map)
            if not isinstance(route, RoutePath):
                return Escalation(EscalationReason.GOAL_UNREACHABLE, (robot_id,))
            if goal in parked or start not in distances_to(
                goal, is_traversable=around_parked
            ):
                return Escalation(
                    EscalationReason.BLOCKED_BY_OCCUPANCY,
                    scope,
                    tuple((parked[c], c) for c in route.cells if c in parked),
                )
        return Escalation(
            EscalationReason.IMPOSSIBLE
            if failure.proven_impossible
            else EscalationReason.NO_JOINT_PLAN,
            scope,
        )

    # -- planning one incident

    def hard_cycles(self, world: WorldState) -> tuple[Scope, ...]:
        return cyclic_components(current_waits(world))

    def plan(
        self,
        world: WorldState,
        incident: ConfirmedRecoveryIncident,
        *,
        max_timestep: int,
    ) -> RecoveryProposal | RecoveryPlanningFailure:
        scope = tuple(robot_id for robot_id, _ in incident.ref.scope_identity)
        if self.warehouse_map is None:
            outcome = RecoveryPlanningFailure(
                RecoveryFailureReason.SOLVER_UNAVAILABLE, "no warehouse map to plan on"
            )
        else:
            outcome = build_recovery_proposal(
                world,
                incident,
                self.warehouse_map,
                parked=self._parked(world, scope),
                max_timestep=max_timestep,
            )
        if isinstance(outcome, RecoveryPlanningFailure):
            self._failed_inputs[scope] = self._planner_inputs(world, scope)
            self._escalate(self._diagnose(world, scope, outcome))
        return outcome

    def record_installed(self, world: WorldState, proposal: RecoveryProposal) -> None:
        phases = self.task_phases(world)
        for robot_id in proposal.plans:
            self._staged.pop(robot_id, None)
            self._interventions[robot_id] = self._interventions.get(robot_id, 0) + 1
        for robot_id, (keeper, _) in list(self._staged.items()):
            # Its keeper has to make room itself now: wait for the keeper's keeper.
            if keeper in proposal.waits_for:
                next_keeper = proposal.waits_for[keeper]
                self._staged[robot_id] = (next_keeper, phases[next_keeper])
        for robot_id, keeper in proposal.waits_for.items():
            self._staged[robot_id] = (keeper, phases[keeper])

    # -- progress

    @staticmethod
    def task_phases(world: WorldState) -> dict[str, TaskPhase]:
        return {
            robot_id: (
                robot.active_task_id,
                None
                if robot.active_task_id is None
                else world.tasks[robot.active_task_id].status,
            )
            for robot_id, robot in world.robots.items()
        }

    def note_progress(self, world: WorldState, before: dict[str, TaskPhase]) -> None:
        """Whoever finished a task phase starts afresh, and so does its group."""
        after = self.task_phases(world)
        advanced = {r for r, phase in after.items() if phase != before.get(r)}
        for robot_id in advanced:
            self._interventions.pop(robot_id, None)
        self.escalations = {
            scope: escalation
            for scope, escalation in self.escalations.items()
            if not advanced & set(scope)
            and all(world.robots[r].position == c for r, c in escalation.blockers)
        }

    @property
    def staged_robots(self) -> tuple[str, ...]:
        return tuple(sorted(self._staged))

    def may_resume(self, world: WorldState, robot_id: str) -> bool:
        """Its keeper has arrived, or the staged robot is in somebody's way itself."""
        keeper, phase = self._staged[robot_id]
        return self.task_phases(world)[keeper] != phase or any(
            blocker == robot_id for _, blocker in current_waits(world)
        )

    def record_resumed(self, robot_id: str) -> None:
        del self._staged[robot_id]

    # -- idle robots that others wait for

    def idle_robots_to_relocate(self, world: WorldState) -> tuple[Task, ...]:
        """Relocation tasks for idle robots in the way, or an escalation for each."""
        waits = current_waits(world)
        idle = {r for r, robot in world.robots.items() if robot.active_task_id is None}
        self._idle_wait = {
            robot_id: self._idle_wait.get(robot_id, 0) + 1
            for robot_id in sorted({blocker for _, blocker in waits} & idle)
        }
        relocations = []
        for robot_id, ticks in self._idle_wait.items():
            if ticks < self.patience:
                continue
            here = world.robots[robot_id].position
            waiting = tuple(sorted({w for w, blocker in waits if blocker == robot_id}))
            refuge = self._refuge(world, here)
            if refuge is None:
                self._escalate(
                    Escalation(
                        EscalationReason.BLOCKED_BY_OCCUPANCY,
                        waiting,
                        ((robot_id, here),),
                    )
                )
                continue
            self._relocations += 1
            # Only robots with a task are ever moved, so making room is a task whose
            # pickup and drop-off are the same cell.
            task = Task(
                f"YIELD-{self._relocations:04d}",
                refuge,
                refuge,
                world.tick,
                relocates_idle_robot=True,
            )
            world.tasks[task.id] = task
            world.assign_task(task.id, robot_id)
            relocations.append(task)
        return tuple(relocations)

    def _refuge(self, world: WorldState, start: Cell) -> Cell | None:
        """Nearest cell that no plan, open task, station or robot needs."""
        if not self.relocate_idle_robots or self.warehouse_map is None:
            return None
        needed = set(self.station_cells) | set(world.occupied_cells())
        for plan in world.plans.values():
            needed |= {action.end for action in plan.remaining}
        for task in world.tasks.values():
            if task.status is not TaskStatus.COMPLETED:
                needed |= {task.pickup, task.dropoff}
        queue, seen = deque([start]), {start}
        while queue:
            cell = queue.popleft()
            if cell not in needed:
                return cell
            for near in neighbors(cell, self.warehouse_map.is_traversable):
                if near not in seen:
                    seen.add(near)
                    queue.append(near)
        return None
