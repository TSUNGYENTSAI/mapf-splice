from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field, replace
from enum import StrEnum

from mapf_splice.confirm import (
    ConfirmedWaitForGraph,
    affected_scope,
    build_confirmed_wait_for,
    cyclic_components,
)
from mapf_splice.domain import ActionRef, ActionStatus, DomainError, Plan
from mapf_splice.preview import PreviewAnalysis, ProspectiveDependency
from mapf_splice.recovery import (
    RecoveryInstallFailure,
    RecoveryPlanningFailure,
    RecoveryProposal,
    RecoveryState,
)
from mapf_splice.traffic import RecoveryAdmissionResult
from mapf_splice.world import WorldState

PlanMember = tuple[str, int]
CandidateIdentity = tuple[PlanMember, ...]


@dataclass(frozen=True, order=True, slots=True)
class ProspectiveDeadlockGroup:
    """A prospective incident candidate with distinct core and scope.

    ``trigger_core_identity`` is the plan-version-scoped cyclic SCC that triggers
    the incident. ``scope_identity`` is the plan-version-scoped upstream blocked
    closure (the affected containment/recovery scope), a superset of the core.
    Both drive candidate stability; concrete evidence does not.
    """

    trigger_core_identity: CandidateIdentity
    scope_identity: CandidateIdentity


class ContainmentState(StrEnum):
    DRAINING = "draining"
    QUIESCENT = "quiescent"
    CONFIRMED_DEADLOCK = "confirmed-deadlock"
    UNSUPPORTED = "unsupported"


class ConfirmationOutcome(StrEnum):
    CONFIRMED_DEADLOCK = "confirmed-deadlock"
    UNSUPPORTED_EXTERNAL = "unsupported-external"
    CLEAR = "clear"


def classify_confirmation(graph: ConfirmedWaitForGraph) -> ConfirmationOutcome:
    """Interpret a facts-only confirmed graph into a control outcome (policy).

    An internal cycle is a hard deadlock. Otherwise a blocker outside the scope
    means that these robots wait for somebody else (unsupported here), and a fully
    in-scope acyclic graph means that one of them can still make progress (clear).
    """
    if graph.cyclic_sccs:
        return ConfirmationOutcome.CONFIRMED_DEADLOCK
    if any(not edge.blocking_in_scope for edge in graph.edges):
        return ConfirmationOutcome.UNSUPPORTED_EXTERNAL
    return ConfirmationOutcome.CLEAR


@dataclass(frozen=True, slots=True)
class SccObservation:
    group: ProspectiveDeadlockGroup
    count: int
    evidence: tuple[ProspectiveDependency, ...]


@dataclass(slots=True)
class Containment:
    """The one live incident: from detection to the end of its confirmation tick."""

    trigger_core_identity: CandidateIdentity
    scope_identity: CandidateIdentity
    state: ContainmentState = ContainmentState.DRAINING
    confirmation_tick: int | None = None
    outcome: ConfirmationOutcome | None = None
    confirmed_graph: ConfirmedWaitForGraph | None = None
    recovery_state: RecoveryState = RecoveryState.NOT_ATTEMPTED
    recovery_proposal: RecoveryProposal | None = None
    recovery_failure: RecoveryPlanningFailure | None = None
    recovery_install_failure: RecoveryInstallFailure | None = None
    install_failure_tick: int | None = None


@dataclass(slots=True)
class InstalledRecovery:
    """What became of a splice after its incident ended. Evidence only.

    Nothing in the kernel waits for it: the ordering that keeps the replaced plans
    safe is part of those plans. It is COMPLETED once each of its plans has been
    carried out or replaced again.
    """

    proposal: RecoveryProposal
    confirmed_graph: ConfirmedWaitForGraph
    installation_tick: int
    recovery_state: RecoveryState = RecoveryState.INSTALLED
    admission: RecoveryAdmissionResult | None = None
    completion_tick: int | None = None

    @property
    def installed_plan_versions(self) -> dict[str, int]:
        return {
            robot_id: version + 1 for robot_id, version in self.proposal.scope_identity
        }

    def is_outstanding(self, world: WorldState) -> bool:
        plans = (
            (world.plans.get(robot_id), version)
            for robot_id, version in self.installed_plan_versions.items()
        )
        return any(
            plan is not None and plan.version == version and plan.remaining
            for plan, version in plans
        )


@dataclass(frozen=True, slots=True)
class DeadlockUpdate:
    observations: tuple[SccObservation, ...]
    stable: tuple[ProspectiveDeadlockGroup, ...]
    expired: tuple[ProspectiveDeadlockGroup, ...]


@dataclass(frozen=True, slots=True)
class ConfirmationResult:
    trigger_core_identity: CandidateIdentity
    scope_identity: CandidateIdentity
    graph: ConfirmedWaitForGraph
    outcome: ConfirmationOutcome


@dataclass(frozen=True, slots=True)
class DeadlockCandidateSnapshot:
    trigger_core_identity: CandidateIdentity
    scope_identity: CandidateIdentity
    observation_count: int
    stable: bool


@dataclass(frozen=True, slots=True)
class DeadlockControllerSnapshot:
    threshold: int
    candidates: tuple[DeadlockCandidateSnapshot, ...]
    containment: Containment | None
    recovery: InstalledRecovery | None


def cyclic_sccs(analysis: PreviewAnalysis) -> tuple[tuple[str, ...], ...]:
    return cyclic_components(
        (dependency.waiting_robot_id, dependency.blocking_robot_id)
        for dependency in analysis.dependencies
    )


@dataclass(slots=True)
class DeadlockController:
    """One incident at a time, and an incident only covers the replacement of plans.

    It starts when a prospective cycle has been stable long enough and ends in the
    tick in which it is confirmed, whether the splice succeeds or not. The next
    incident may involve the same robots while they still carry out the last splice.
    While an incident is live, no candidate accrues an eligible stability count.
    """

    stable_scc_observation_threshold: int = 2
    _counts: dict[ProspectiveDeadlockGroup, int] = field(
        default_factory=dict, init=False
    )
    _active: Containment | None = field(default=None, init=False)
    _installed: list[InstalledRecovery] = field(default_factory=list, init=False)

    def __post_init__(self) -> None:
        if self.stable_scc_observation_threshold < 1:
            raise ValueError("stable SCC observation threshold must be positive")

    @property
    def containment(self) -> Containment | None:
        return self._active

    @property
    def installed_recoveries(self) -> tuple[InstalledRecovery, ...]:
        """Splices whose plans are still being carried out, oldest first."""
        return tuple(self._installed)

    def snapshot(self) -> DeadlockControllerSnapshot:
        """Serialize current state read-only; callers refresh() beforehand."""
        active = self._active
        return DeadlockControllerSnapshot(
            threshold=self.stable_scc_observation_threshold,
            candidates=tuple(
                DeadlockCandidateSnapshot(
                    trigger_core_identity=group.trigger_core_identity,
                    scope_identity=group.scope_identity,
                    observation_count=count,
                    stable=(
                        active is not None
                        and group.scope_identity == active.scope_identity
                        and group.trigger_core_identity == active.trigger_core_identity
                    ),
                )
                for group, count in sorted(self._counts.items())
            ),
            containment=None if active is None else replace(active),
            recovery=next(
                (item for item in self._installed if item.completion_tick is not None),
                self._installed[-1] if self._installed else None,
            ),
        )

    def observe(
        self,
        analysis: PreviewAnalysis,
        plan_versions: Mapping[str, int],
        *,
        obligations: Iterable[tuple[str, str]] = (),
        hard_cycles: Iterable[tuple[str, ...]] = (),
        is_refused: Callable[[tuple[str, ...]], bool] = lambda scope: False,
    ) -> DeadlockUpdate:
        """Count how long each prospective cycle has been stable; open the first.

        ``obligations`` are (waiting, awaited) robots of all current plans. Whoever
        still waits for an action of a plan that gets replaced has to be replaced
        with it, so they widen the scope but never form a cycle by themselves.
        ``hard_cycles`` block each other already and go first: otherwise a merely
        prospective candidate could be opened and refuted over and over while the
        real deadlock behind it is never looked at. ``is_refused`` holds back scopes
        for which nothing has changed since their last failed attempt.
        """
        # While an incident is active, candidate accumulation is frozen: no new
        # incident forms and no count changes. Prospective evidence still lives
        # in the preview graph itself.
        if self._active is not None:
            return DeadlockUpdate((), (), ())

        edges = [
            (dependency.waiting_robot_id, dependency.blocking_robot_id)
            for dependency in analysis.dependencies
        ]
        scope_edges = [*edges, *obligations]
        hard = [set(cycle) for cycle in hard_cycles]

        def urgency(
            group: ProspectiveDeadlockGroup,
        ) -> tuple[bool, ProspectiveDeadlockGroup]:
            core = {robot_id for robot_id, _ in group.trigger_core_identity}
            return not any(cycle <= core for cycle in hard), group

        current: dict[ProspectiveDeadlockGroup, tuple[ProspectiveDependency, ...]] = {}
        for core_members in cyclic_sccs(analysis):
            scope_members = affected_scope(scope_edges, core_members)
            if is_refused(scope_members):
                continue
            group = ProspectiveDeadlockGroup(
                trigger_core_identity=tuple(
                    (robot_id, plan_versions[robot_id]) for robot_id in core_members
                ),
                scope_identity=tuple(
                    (robot_id, plan_versions[robot_id]) for robot_id in scope_members
                ),
            )
            scope_set = set(scope_members)
            evidence = tuple(
                dependency
                for dependency in analysis.dependencies
                if dependency.waiting_robot_id in scope_set
                and dependency.blocking_robot_id in scope_set
            )
            current[group] = evidence

        expired = tuple(sorted(set(self._counts) - set(current)))
        for group in expired:
            del self._counts[group]

        stable: list[ProspectiveDeadlockGroup] = []
        observations: list[SccObservation] = []
        for group in sorted(current, key=urgency):
            count = self._counts.get(group, 0) + 1
            self._counts[group] = count
            observations.append(SccObservation(group, count, current[group]))
            if self._active is None and count >= self.stable_scc_observation_threshold:
                self._active = Containment(
                    trigger_core_identity=group.trigger_core_identity,
                    scope_identity=group.scope_identity,
                )
                stable.append(group)
        return DeadlockUpdate(tuple(observations), tuple(stable), expired)

    def refresh(self, world: WorldState) -> CandidateIdentity | None:
        """Drop the active incident if any scope robot or plan version changed.

        The frozen affected scope (which includes the trigger core) is checked,
        so an upstream blocked robot re-planning also invalidates the incident.
        Mutates controller state, so the control phase must call this explicitly;
        read-only observers (snapshot) never trigger it. Returns the invalidated
        scope identity for event emission, or None.
        """
        active = self._active
        if active is None:
            return None
        if any(
            robot_id not in world.robots
            or world.robots[robot_id].plan_version != version
            or robot_id not in world.plans
            or world.plans[robot_id].version != version
            for robot_id, version in active.scope_identity
        ):
            self._release()
            return active.scope_identity
        return None

    def is_contained(self, plan: Plan) -> bool:
        active = self._active
        return (
            active is not None
            and (plan.robot_id, plan.version) in active.scope_identity
        )

    def newly_quiescent(self, world: WorldState) -> tuple[CandidateIdentity, ...]:
        active = self._active
        if active is None or active.state is not ContainmentState.DRAINING:
            return ()
        if self._is_quiescent(world, active.scope_identity):
            active.state = ContainmentState.QUIESCENT
            return (active.scope_identity,)
        return ()

    @staticmethod
    def _is_quiescent(world: WorldState, identity: CandidateIdentity) -> bool:
        for robot_id, version in identity:
            robot = world.robots[robot_id]
            plan = world.plans.get(robot_id)
            if (
                robot.plan_version != version
                or robot.active_action_ref is not None
                or world.reservations.committed_actions(robot_id, version)
                or plan is None
                or any(action.status is ActionStatus.RUNNING for action in plan.actions)
            ):
                return False
        return True

    def confirm(self, world: WorldState, tick: int) -> ConfirmationResult | None:
        """Confirm a quiescent incident exactly once.

        An acyclic in-scope graph releases the robots at once. The other outcomes
        stay visible until ``close_confirmed`` at the end of the tick.
        """
        active = self._active
        if active is None or active.state is not ContainmentState.QUIESCENT:
            return None
        graph = build_confirmed_wait_for(world, active.scope_identity, tick=tick)
        outcome = classify_confirmation(graph)
        active.confirmation_tick = tick
        active.outcome = outcome
        active.confirmed_graph = graph
        result = ConfirmationResult(
            trigger_core_identity=active.trigger_core_identity,
            scope_identity=active.scope_identity,
            graph=graph,
            outcome=outcome,
        )
        if outcome is ConfirmationOutcome.CONFIRMED_DEADLOCK:
            active.state = ContainmentState.CONFIRMED_DEADLOCK
        elif outcome is ConfirmationOutcome.UNSUPPORTED_EXTERNAL:
            active.state = ContainmentState.UNSUPPORTED
        else:  # CLEAR: false positive, release and resume admission next tick.
            self._release()
        return result

    def record_recovery(
        self,
        result: RecoveryProposal | RecoveryPlanningFailure,
    ) -> None:
        """Attach a recovery proposal or typed failure to the incident once.

        Only a confirmed-deadlock incident that has not yet attempted recovery
        records a result; further calls are ignored. Another attempt needs another
        incident.

        A proposal must cover the frozen affected scope exactly; a proposal
        scoped only to the trigger core (or to stale plan versions) is rejected
        so the recovery scope can never silently collapse back to the core.
        """
        active = self._active
        if (
            active is None
            or active.state is not ContainmentState.CONFIRMED_DEADLOCK
            or active.recovery_state is not RecoveryState.NOT_ATTEMPTED
        ):
            return
        if isinstance(result, RecoveryProposal):
            if active.confirmation_tick is None:
                raise DomainError(
                    "confirmed recovery incident has no confirmation tick"
                )
            expected_ref = (
                active.trigger_core_identity,
                active.scope_identity,
                active.confirmation_tick,
            )
            actual_ref = (
                result.incident_ref.trigger_core_identity,
                result.incident_ref.scope_identity,
                result.incident_ref.confirmation_tick,
            )
            if actual_ref != expected_ref:
                raise DomainError(
                    "recovery proposal incident does not match active incident"
                )
            if dict(result.expected_plan_versions) != dict(active.scope_identity):
                raise DomainError(
                    "recovery proposal versions do not match active containment scope"
                )
            active.recovery_proposal = result
            active.recovery_state = RecoveryState.PROPOSAL_READY
        else:
            active.recovery_failure = result
            active.recovery_state = RecoveryState.UNSUPPORTED_OR_FAILED

    def record_install_success(self, versions: Mapping[str, int], *, tick: int) -> None:
        """The splice is published, and with that the incident is over."""
        active = self._active
        if active is None or active.recovery_state is not RecoveryState.PROPOSAL_READY:
            raise DomainError("recovery installation is not proposal-ready")
        expected = {
            robot_id: version + 1 for robot_id, version in active.scope_identity
        }
        if dict(versions) != expected:
            raise DomainError("installed recovery versions do not match scope")
        assert active.recovery_proposal is not None
        assert active.confirmed_graph is not None
        self._installed.append(
            InstalledRecovery(active.recovery_proposal, active.confirmed_graph, tick)
        )
        self._release()

    def close_confirmed(self) -> None:
        """End an incident that was confirmed but did not lead to a splice."""
        if self._active is not None and self._active.confirmation_tick is not None:
            self._release()

    def record_recovery_admission(self, result: RecoveryAdmissionResult) -> None:
        evaluated = {(item.robot_id, item.plan_version) for item in result.robots}
        for recovery in self._installed:
            if evaluated & set(recovery.installed_plan_versions.items()):
                recovery.admission = result

    def record_action_started(self, action_ref: ActionRef) -> None:
        for recovery in self._installed:
            if (
                recovery.recovery_state is RecoveryState.INSTALLED
                and recovery.installed_plan_versions.get(action_ref.robot_id)
                == action_ref.plan_version
            ):
                recovery.recovery_state = RecoveryState.EXECUTING

    def record_install_failure(
        self, failure: RecoveryInstallFailure, *, tick: int
    ) -> None:
        active = self._active
        if active is None or active.recovery_state is not RecoveryState.PROPOSAL_READY:
            raise DomainError("recovery installation is not proposal-ready")
        active.recovery_install_failure = failure
        active.install_failure_tick = tick
        active.recovery_state = RecoveryState.INSTALL_FAILED

    def complete_recovery_if_done(self, world: WorldState, *, tick: int) -> bool:
        """Mark one splice none of whose plans is left to carry out."""
        for recovery in self._installed:
            if not recovery.is_outstanding(world):
                recovery.completion_tick = tick
                recovery.recovery_state = RecoveryState.COMPLETED
                return True
        return False

    def forget_completed_recovery(self) -> None:
        self._installed = [
            item for item in self._installed if item.completion_tick is None
        ]

    def _release(self) -> None:
        self._active = None
        self._counts.clear()
