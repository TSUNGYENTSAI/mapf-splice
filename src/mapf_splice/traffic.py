from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum

from mapf_splice.domain import (
    Action,
    ActionRef,
    ActionStatus,
    Cell,
    Plan,
    Resource,
    VertexResource,
)


class TrafficError(ValueError):
    """Raised when committed reservation state is used inconsistently."""


@dataclass(frozen=True, slots=True)
class ReservationConflict:
    requested_by: ActionRef
    resource: Resource
    reserved_by: tuple[ActionRef, ...] = ()
    occupied_by: str | None = None


@dataclass(frozen=True, slots=True)
class AdmissionDecision:
    accepted: bool
    requested_actions: tuple[ActionRef, ...]
    safe_prefix_length: int
    conflicts: tuple[ReservationConflict, ...] = ()


class AdmissionProfile(StrEnum):
    NORMAL_K_CRUISE = "normal-k-cruise"
    RECOVERY_ADG_BOUNDED_PREFIX = "recovery-adg-bounded-prefix"


class RecoveryBlockedReason(StrEnum):
    UNMET_CROSS_ROBOT_DEPENDENCY = "unmet-cross-robot-dependency"
    OCCUPIED_RESOURCE = "occupied-resource"
    COMMITTED_RESOURCE_CONFLICT = "committed-resource-conflict"
    STAGED_RESOURCE_CONFLICT = "staged-resource-conflict"
    NO_CAPACITY = "no-capacity"
    PLAN_COMPLETE = "plan-complete"


@dataclass(frozen=True, slots=True)
class RecoveryBlocker:
    """``internal`` blockers are awaited by the ADG or are coordinated themselves."""

    resource: Resource | None
    robot_id: str
    action_ref: ActionRef | None
    internal: bool


@dataclass(frozen=True, slots=True)
class RecoveryRobotAdmissionResult:
    robot_id: str
    plan_version: int
    completed_prefix_length: int
    existing_committed_prefix: tuple[ActionRef, ...]
    remaining_capacity: int
    candidate_frontier_index: int | None
    evaluated_actions: tuple[ActionRef, ...]
    granted_actions: tuple[ActionRef, ...]
    first_blocked_action: ActionRef | None
    blocked_reason: RecoveryBlockedReason | None
    blocking_resource: Resource | None
    blockers: tuple[RecoveryBlocker, ...]
    resulting_committed_prefix_length: int


@dataclass(frozen=True, slots=True)
class RecoveryAdmissionResult:
    profile: AdmissionProfile
    tick: int
    horizon: int
    robots: tuple[RecoveryRobotAdmissionResult, ...]
    evaluation_order: tuple[ActionRef, ...]
    staged_grants: tuple[ActionRef, ...]
    published: bool

    @property
    def participants(self) -> tuple[str, ...]:
        return tuple(robot.robot_id for robot in self.robots)

    @property
    def has_external_block(self) -> bool:
        return any(
            blocker.internal is False
            for robot in self.robots
            for blocker in robot.blockers
        )


@dataclass(slots=True)
class CommittedReservationLedger:
    horizon: int
    _owners_by_resource: dict[Resource, set[ActionRef]] = field(
        default_factory=dict,
        init=False,
        repr=False,
    )
    _resources_by_action: dict[ActionRef, set[Resource]] = field(
        default_factory=dict,
        init=False,
        repr=False,
    )
    _initialized_plans: set[tuple[str, int]] = field(
        default_factory=set,
        init=False,
        repr=False,
    )

    def __post_init__(self) -> None:
        if self.horizon < 1:
            raise TrafficError("committed horizon must be positive")

    @staticmethod
    def _same_plan(left: ActionRef, right: ActionRef) -> bool:
        return (
            left.robot_id == right.robot_id and left.plan_version == right.plan_version
        )

    def _conflicts_for(
        self,
        action: Action,
        occupied: Mapping[Cell, str],
        owners_by_resource: Mapping[Resource, set[ActionRef]],
    ) -> tuple[ReservationConflict, ...]:
        conflicts: list[ReservationConflict] = []
        for resource in action.claims:
            reserved_by = tuple(
                sorted(
                    owner
                    for owner in owners_by_resource.get(resource, set())
                    if not self._same_plan(owner, action.ref)
                )
            )
            occupied_by = None
            if isinstance(resource, VertexResource):
                owner_id = occupied.get(resource.cell)
                if owner_id is not None and owner_id != action.ref.robot_id:
                    occupied_by = owner_id
            if reserved_by or occupied_by is not None:
                conflicts.append(
                    ReservationConflict(
                        requested_by=action.ref,
                        resource=resource,
                        reserved_by=reserved_by,
                        occupied_by=occupied_by,
                    )
                )
        return tuple(conflicts)

    def conflicts_for(
        self,
        action: Action,
        *,
        occupied: Mapping[Cell, str],
    ) -> tuple[ReservationConflict, ...]:
        """Report an action's conflicts against current committed state (read-only)."""
        return self._conflicts_for(action, occupied, self._owners_by_resource)

    def _evaluate(
        self,
        actions: Sequence[Action],
        occupied: Mapping[Cell, str],
        owners_by_resource: Mapping[Resource, set[ActionRef]],
    ) -> AdmissionDecision:
        conflicts: list[ReservationConflict] = []
        safe_prefix_length = 0
        prefix_clear = True
        for action in actions:
            if action.status is not ActionStatus.PLANNED:
                raise TrafficError("only planned actions can acquire reservations")
            action_conflicts = self._conflicts_for(
                action,
                occupied,
                owners_by_resource,
            )
            if action_conflicts:
                prefix_clear = False
                conflicts.extend(action_conflicts)
            elif prefix_clear:
                safe_prefix_length += 1
        return AdmissionDecision(
            accepted=not conflicts,
            requested_actions=tuple(action.ref for action in actions),
            safe_prefix_length=safe_prefix_length,
            conflicts=tuple(conflicts),
        )

    def _commit(self, actions: Sequence[Action]) -> None:
        for action in actions:
            action_resources = self._resources_by_action.setdefault(action.ref, set())
            for resource in action.claims:
                self._owners_by_resource.setdefault(resource, set()).add(action.ref)
                action_resources.add(resource)

    def _publish_recovery_grants(
        self,
        actions: Sequence[Action],
        staged_owners: dict[Resource, set[ActionRef]],
    ) -> None:
        """Publish one fully staged recovery phase as an aggregate swap."""
        staged_resources = {
            ref: set(resources) for ref, resources in self._resources_by_action.items()
        }
        for action in actions:
            staged_resources.setdefault(action.ref, set()).update(action.claims)
        self._owners_by_resource = staged_owners
        self._resources_by_action = staged_resources

    @staticmethod
    def _stage(
        actions: Sequence[Action],
        owners_by_resource: dict[Resource, set[ActionRef]],
    ) -> None:
        for action in actions:
            for resource in action.claims:
                owners_by_resource.setdefault(resource, set()).add(action.ref)

    def acquire_initial_batch(
        self,
        plans: Sequence[Plan],
        *,
        occupied: Mapping[Cell, str],
    ) -> dict[str, AdmissionDecision]:
        by_robot: dict[str, Plan] = {}
        for plan in plans:
            if plan.robot_id in by_robot:
                raise TrafficError("initial batch contains duplicate robot requests")
            key = (plan.robot_id, plan.version)
            if key in self._initialized_plans or self.committed_actions(*key):
                raise TrafficError("plan already performed initial admission")
            by_robot[plan.robot_id] = plan

        staged_owners = {
            resource: set(owners)
            for resource, owners in self._owners_by_resource.items()
        }
        decisions: dict[str, AdmissionDecision] = {}
        accepted: list[tuple[Plan, Sequence[Action]]] = []
        for robot_id in sorted(by_robot):
            plan = by_robot[robot_id]
            actions = plan.actions[: self.horizon]
            decision = self._evaluate(actions, occupied, staged_owners)
            decisions[robot_id] = decision
            if decision.accepted:
                self._stage(actions, staged_owners)
                accepted.append((plan, actions))

        for plan, actions in accepted:
            self._commit(actions)
            self._initialized_plans.add((plan.robot_id, plan.version))
        return decisions

    @staticmethod
    def _completed_prefix(plan: Plan) -> int:
        prefix = 0
        while (
            prefix < len(plan.actions)
            and plan.actions[prefix].status is ActionStatus.COMPLETED
        ):
            prefix += 1
        if any(
            action.status is ActionStatus.COMPLETED for action in plan.actions[prefix:]
        ):
            raise TrafficError("completed actions must form a sequential prefix")
        return prefix

    def release_completed(self, plan: Plan, completed_action_index: int) -> None:
        key = (plan.robot_id, plan.version)
        if key not in self._initialized_plans:
            raise TrafficError("plan has not completed initial admission")
        if not 0 <= completed_action_index < len(plan.actions):
            raise TrafficError("completed action index is outside the plan")
        action = plan.actions[completed_action_index]
        if action.status is not ActionStatus.COMPLETED:
            raise TrafficError("only completed actions may release reservations")
        committed = self.committed_actions(*key)
        if action.ref not in committed:
            raise TrafficError("completed action does not own a reservation")
        if self._completed_prefix(plan) != completed_action_index + 1:
            raise TrafficError("completed action is not the execution frontier")
        if any(ref.action_index < completed_action_index for ref in committed):
            raise TrafficError("an earlier completed action still owns reservations")
        self._release_action_unchecked(action.ref)

    def _frontier_action(self, plan: Plan) -> Action | None:
        key = (plan.robot_id, plan.version)
        if key not in self._initialized_plans:
            raise TrafficError("plan has not completed initial admission")
        prefix = self._completed_prefix(plan)
        committed = self.committed_actions(*key)
        indices = tuple(ref.action_index for ref in committed)
        if any(index < prefix for index in indices):
            raise TrafficError("completed action still owns reservations")
        if indices and indices != tuple(range(prefix, prefix + len(indices))):
            raise TrafficError("committed actions do not form a contiguous frontier")
        if len(committed) >= self.horizon:
            return None
        frontier_index = prefix + len(committed)
        if frontier_index >= len(plan.actions):
            return None
        action = plan.actions[frontier_index]
        if action.status is not ActionStatus.PLANNED:
            raise TrafficError("frontier action must be planned")
        return action

    def replenish_batch(
        self,
        plans: Sequence[Plan],
        *,
        occupied: Mapping[Cell, str],
    ) -> dict[str, AdmissionDecision]:
        by_robot: dict[str, Plan] = {}
        for plan in plans:
            if plan.robot_id in by_robot:
                raise TrafficError("replenishment batch contains duplicate robots")
            by_robot[plan.robot_id] = plan

        staged_owners = {
            resource: set(owners)
            for resource, owners in self._owners_by_resource.items()
        }
        decisions: dict[str, AdmissionDecision] = {}
        accepted: list[Action] = []
        for robot_id in sorted(by_robot):
            action = self._frontier_action(by_robot[robot_id])
            if action is None:
                decisions[robot_id] = AdmissionDecision(True, (), 0)
                continue
            decision = self._evaluate((action,), occupied, staged_owners)
            decisions[robot_id] = decision
            if decision.accepted:
                self._stage((action,), staged_owners)
                accepted.append(action)
        self._commit(accepted)
        return decisions

    def admit_batch(
        self,
        plans: Sequence[Plan],
        *,
        occupied: Mapping[Cell, str],
    ) -> dict[str, AdmissionDecision]:
        """Admit initial windows and rolling frontiers in one arbitration batch."""
        by_robot: dict[str, Plan] = {}
        requests: dict[str, tuple[Action, ...]] = {}
        initialize: set[str] = set()
        for plan in plans:
            if plan.robot_id in by_robot:
                raise TrafficError("admission batch contains duplicate robots")
            by_robot[plan.robot_id] = plan
            key = (plan.robot_id, plan.version)
            if key in self._initialized_plans:
                frontier = self._frontier_action(plan)
                requests[plan.robot_id] = () if frontier is None else (frontier,)
            else:
                if self.committed_actions(*key):
                    raise TrafficError("uninitialized plan already owns reservations")
                requests[plan.robot_id] = plan.actions[: self.horizon]
                initialize.add(plan.robot_id)

        staged_owners = {
            resource: set(owners)
            for resource, owners in self._owners_by_resource.items()
        }
        decisions: dict[str, AdmissionDecision] = {}
        accepted: list[Action] = []
        for robot_id in sorted(by_robot):
            actions = requests[robot_id]
            decision = self._evaluate(actions, occupied, staged_owners)
            decisions[robot_id] = decision
            if decision.accepted:
                self._stage(actions, staged_owners)
                accepted.extend(actions)
        self._commit(accepted)
        for robot_id in initialize:
            if decisions[robot_id].accepted:
                plan = by_robot[robot_id]
                self._initialized_plans.add((robot_id, plan.version))
        return decisions

    def admit_normal_batch(
        self,
        plans: Sequence[Plan],
        *,
        occupied: Mapping[Cell, str],
    ) -> dict[str, AdmissionDecision]:
        """Explicit NORMAL_K_CRUISE entry point; semantics match admit_batch."""
        return self.admit_batch(plans, occupied=occupied)

    def admit_recovery_group(
        self,
        plans: Sequence[Plan],
        *,
        occupied: Mapping[Cell, str],
        tick: int,
    ) -> RecoveryAdmissionResult:
        """Grant bounded prefixes to plans that still have to wait for other robots.

        The plans may come from different splices. In every layer each robot asks for
        one more action, so nobody takes a whole window ahead of the others. An action
        with an open obligation is never granted: a grant would reserve ground that
        its predecessor may still need.
        """
        by_robot = {plan.robot_id: plan for plan in plans}
        if len(by_robot) != len(plans):
            raise TrafficError("recovery admission contains duplicate robots")
        participants = tuple(sorted(by_robot))

        staged_owners = {
            resource: set(owners)
            for resource, owners in self._owners_by_resource.items()
        }
        completed: dict[str, int] = {}
        existing: dict[str, tuple[ActionRef, ...]] = {}
        for robot_id in participants:
            plan = by_robot[robot_id]
            prefix = self._completed_prefix(plan)
            committed = self.committed_actions(robot_id, plan.version)
            indices = tuple(ref.action_index for ref in committed)
            if indices != tuple(range(prefix, prefix + len(indices))):
                raise TrafficError(
                    f"committed actions of {robot_id} do not form its frontier"
                )
            if len(committed) > self.horizon:
                raise TrafficError(f"committed prefix of {robot_id} exceeds horizon")
            completed[robot_id], existing[robot_id] = prefix, committed

        evaluated: dict[str, list[ActionRef]] = {r: [] for r in participants}
        granted: dict[str, list[ActionRef]] = {r: [] for r in participants}
        blocked: dict[
            str,
            tuple[
                RecoveryBlockedReason,
                ActionRef | None,
                Resource | None,
                tuple[RecoveryBlocker, ...],
            ],
        ] = {}
        evaluation_order: list[ActionRef] = []
        staged: list[Action] = []
        for _layer in range(self.horizon):
            for robot_id in participants:
                plan = by_robot[robot_id]
                held = len(existing[robot_id]) + len(granted[robot_id])
                if robot_id in blocked or held >= self.horizon:
                    continue
                index = completed[robot_id] + held
                if index >= len(plan.actions):
                    blocked[robot_id] = (
                        RecoveryBlockedReason.PLAN_COMPLETE,
                        None,
                        None,
                        (),
                    )
                    continue
                action = plan.actions[index]
                evaluation_order.append(action.ref)
                evaluated[robot_id].append(action.ref)
                if action.obligations:
                    awaited = min(action.obligations)
                    blocked[robot_id] = (
                        RecoveryBlockedReason.UNMET_CROSS_ROBOT_DEPENDENCY,
                        action.ref,
                        None,
                        (RecoveryBlocker(None, awaited.robot_id, awaited, True),),
                    )
                    continue
                conflicts = self._conflicts_for(action, occupied, staged_owners)
                if conflicts:
                    blocked[robot_id] = self._describe_block(
                        action, conflicts, participants
                    )
                    continue
                self._stage((action,), staged_owners)
                staged.append(action)
                granted[robot_id].append(action.ref)

        self._publish_recovery_grants(staged, staged_owners)
        robots = []
        for robot_id in participants:
            plan = by_robot[robot_id]
            if granted[robot_id]:
                self._initialized_plans.add((robot_id, plan.version))
            frontier = completed[robot_id] + len(existing[robot_id])
            reason, action_ref, resource, blockers = blocked.get(
                robot_id, (None, None, None, ())
            )
            robots.append(
                RecoveryRobotAdmissionResult(
                    robot_id=robot_id,
                    plan_version=plan.version,
                    completed_prefix_length=completed[robot_id],
                    existing_committed_prefix=existing[robot_id],
                    remaining_capacity=self.horizon - len(existing[robot_id]),
                    candidate_frontier_index=(
                        frontier if frontier < len(plan.actions) else None
                    ),
                    evaluated_actions=tuple(evaluated[robot_id]),
                    granted_actions=tuple(granted[robot_id]),
                    first_blocked_action=action_ref,
                    blocked_reason=reason,
                    blocking_resource=resource,
                    blockers=blockers,
                    resulting_committed_prefix_length=(
                        len(existing[robot_id]) + len(granted[robot_id])
                    ),
                )
            )
        return RecoveryAdmissionResult(
            profile=AdmissionProfile.RECOVERY_ADG_BOUNDED_PREFIX,
            tick=tick,
            horizon=self.horizon,
            robots=tuple(robots),
            evaluation_order=tuple(evaluation_order),
            staged_grants=tuple(action.ref for action in staged),
            published=True,
        )

    def _describe_block(
        self,
        action: Action,
        conflicts: tuple[ReservationConflict, ...],
        participants: tuple[str, ...],
    ) -> tuple[
        RecoveryBlockedReason, ActionRef, Resource, tuple[RecoveryBlocker, ...]
    ]:
        """Every blocker of one refused action, whoever it belongs to."""
        blockers: set[tuple[Resource, str, ActionRef | None]] = set()
        for conflict in conflicts:
            if conflict.occupied_by is not None:
                blockers.add((conflict.resource, conflict.occupied_by, None))
            blockers |= {
                (conflict.resource, owner.robot_id, owner)
                for owner in conflict.reserved_by
            }
        if any(conflict.occupied_by is not None for conflict in conflicts):
            reason = RecoveryBlockedReason.OCCUPIED_RESOURCE
        elif any(
            owner in self._resources_by_action
            for conflict in conflicts
            for owner in conflict.reserved_by
        ):
            reason = RecoveryBlockedReason.COMMITTED_RESOURCE_CONFLICT
        else:
            reason = RecoveryBlockedReason.STAGED_RESOURCE_CONFLICT
        return (
            reason,
            action.ref,
            conflicts[0].resource,
            tuple(
                RecoveryBlocker(resource, blocker_id, ref, blocker_id in participants)
                for resource, blocker_id, ref in sorted(
                    blockers,
                    key=lambda item: (
                        repr(item[0]),
                        item[1],
                        -1 if item[2] is None else item[2].action_index,
                        repr(item[2]),
                    ),
                )
            ),
        )

    def _release_action_unchecked(self, action_ref: ActionRef) -> None:
        resources = self._resources_by_action.pop(action_ref, set())
        for resource in resources:
            owners = self._owners_by_resource[resource]
            owners.discard(action_ref)
            if not owners:
                del self._owners_by_resource[resource]

    def release_unexecuted_plan(self, plan: Plan) -> None:
        key = (plan.robot_id, plan.version)
        refs = self.committed_actions(*key)
        for ref in refs:
            if plan.actions[ref.action_index].status is not ActionStatus.PLANNED:
                raise TrafficError(
                    "only planned actions may be released during plan replacement"
                )
        for ref in refs:
            self._release_action_unchecked(ref)
        self._initialized_plans.discard(key)

    def retire_completed_plan(self, plan: Plan) -> None:
        if any(action.status is not ActionStatus.COMPLETED for action in plan.actions):
            raise TrafficError("only a completed plan can be retired")
        key = (plan.robot_id, plan.version)
        if self.committed_actions(*key):
            raise TrafficError("completed plan still owns reservations")
        self._initialized_plans.discard(key)

    def plan_initialized(self, plan: Plan) -> bool:
        return (plan.robot_id, plan.version) in self._initialized_plans

    def committed_actions(
        self,
        robot_id: str,
        plan_version: int,
    ) -> tuple[ActionRef, ...]:
        return tuple(
            sorted(
                ref
                for ref in self._resources_by_action
                if ref.robot_id == robot_id and ref.plan_version == plan_version
            )
        )

    def owners(self, resource: Resource) -> tuple[ActionRef, ...]:
        return tuple(sorted(self._owners_by_resource.get(resource, set())))

    def all_committed_actions(self) -> tuple[ActionRef, ...]:
        return tuple(sorted(self._resources_by_action))

    def reservation_snapshot(
        self,
    ) -> tuple[tuple[Resource, tuple[ActionRef, ...]], ...]:
        """Return immutable, deterministically ordered committed ownership."""
        return tuple(
            (resource, tuple(sorted(owners)))
            for resource, owners in sorted(
                self._owners_by_resource.items(), key=lambda item: repr(item[0])
            )
        )
