from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field

from mapf_splice.deadlock import (
    CandidateIdentity,
    ConfirmationOutcome,
    DeadlockController,
    DeadlockUpdate,
)
from mapf_splice.delay import DeterministicDelaySchedule
from mapf_splice.dispatch import dispatch_pending_tasks
from mapf_splice.domain import Action, ActionStatus, Cell, Plan, TaskStatus
from mapf_splice.orchestration import RecoveryOrchestrator
from mapf_splice.planning import next_required_action
from mapf_splice.preview import PreviewAnalysis, analyze_preview, resource_label
from mapf_splice.recovery import (
    DEFAULT_RECOVERY_MAX_TIMESTEP,
    ConfirmedRecoveryIncident,
    RecoveryIncidentRef,
    RecoveryInstallFailure,
    RecoveryProposal,
    RecoveryState,
    commit_recovery_splice,
)
from mapf_splice.replay import FrameRecorder
from mapf_splice.routing import NoPath
from mapf_splice.scenario import ScenarioBundle, build_initial_world
from mapf_splice.tasking import (
    complete_dropoff,
    complete_pickup,
    resume_leg,
    start_dropoff_leg,
    start_pickup_leg,
)
from mapf_splice.trace import EventKind, EventTrace, TickPhase
from mapf_splice.workload import SeededTaskStream
from mapf_splice.world import WorldState, WorldStateError


@dataclass(slots=True)
class DeterministicSimulator:
    world: WorldState
    is_traversable: Callable[[Cell], bool]
    delay_schedule: DeterministicDelaySchedule
    base_action_duration_ticks: int = 1
    trace: EventTrace = field(default_factory=EventTrace)
    deadlock_controller: DeadlockController = field(default_factory=DeadlockController)
    orchestrator: RecoveryOrchestrator = field(default_factory=RecoveryOrchestrator)
    recorder: FrameRecorder | None = None
    task_stream: SeededTaskStream | None = None
    recovery_max_timestep: int = DEFAULT_RECOVERY_MAX_TIMESTEP

    def __post_init__(self) -> None:
        if self.base_action_duration_ticks < 1:
            raise ValueError("base action duration must be positive")

    @classmethod
    def from_scenario(
        cls,
        scenario: ScenarioBundle,
        *,
        committed_horizon: int | None = None,
        relocate_idle_robots: bool = False,
    ) -> DeterministicSimulator:
        execution = scenario.data["execution"]
        delay = execution["delay_schedule"]
        stable_ticks = scenario.data["deadlock_analysis"][
            "stable_scc_observation_threshold"
        ]
        return cls(
            world=build_initial_world(
                scenario,
                committed_horizon=committed_horizon,
            ),
            is_traversable=scenario.warehouse_map.is_traversable,
            delay_schedule=DeterministicDelaySchedule(
                seed=delay["seed"],
                probability=delay["probability"],
                minimum_extra_ticks=delay["extra_wait_ticks"]["minimum"],
                maximum_extra_ticks=delay["extra_wait_ticks"]["maximum"],
            ),
            base_action_duration_ticks=execution["base_move_duration_ticks"],
            deadlock_controller=DeadlockController(stable_ticks),
            orchestrator=RecoveryOrchestrator(
                warehouse_map=scenario.warehouse_map,
                station_cells=frozenset(scenario.stations.values()),
                relocate_idle_robots=relocate_idle_robots,
                patience=stable_ticks,
            ),
        )

    def _running_actions(self) -> tuple[tuple[str, Action], ...]:
        self.world.validate()
        return tuple(
            (robot_id, self.world.action(robot.active_action_ref))
            for robot_id, robot in sorted(self.world.robots.items())
            if robot.active_action_ref is not None
        )

    def _complete_due_actions(self) -> tuple[tuple[str, Action], ...]:
        running = self._running_actions()
        due = tuple(
            (robot_id, action)
            for robot_id, action in running
            if self.world.robots[robot_id].remaining_ticks == 1
        )
        occupied = self.world.occupied_cells()
        targets: dict[Cell, str] = {}
        for robot_id, action in due:
            occupant = occupied.get(action.end)
            if occupant is not None and occupant != robot_id:
                raise WorldStateError("due completion target is still occupied")
            other = targets.get(action.end)
            if other is not None and other != robot_id:
                raise WorldStateError("due completions share a target vertex")
            targets[action.end] = robot_id

        due_ids = {robot_id for robot_id, _ in due}
        for robot_id, action in running:
            robot = self.world.robots[robot_id]
            if robot_id in due_ids:
                action.transition_to(ActionStatus.COMPLETED)
                robot.position = action.end
                robot.active_action_ref = None
                robot.remaining_ticks = 0
                self.trace.append(
                    tick=self.world.tick,
                    phase=TickPhase.APPLY_COMPLETIONS,
                    kind=EventKind.ACTION_COMPLETED,
                    robot_id=robot_id,
                    task_id=self.world.plans[robot_id].task_id,
                    action_ref=action.ref,
                )
            else:
                robot.remaining_ticks -= 1
        self.world.validate()
        return due

    def _release_completed(self, due: tuple[tuple[str, Action], ...]) -> None:
        for robot_id, action in due:
            plan = self.world.plans[robot_id]
            self.world.reservations.release_completed(plan, action.ref.action_index)
            self.trace.append(
                tick=self.world.tick,
                phase=TickPhase.RELEASE_RESERVATIONS,
                kind=EventKind.RESERVATION_RELEASED,
                robot_id=robot_id,
                task_id=plan.task_id,
                action_ref=action.ref,
            )
        self.world.discharge_met_obligations()

    @staticmethod
    def _plan_complete(world: WorldState, robot_id: str) -> bool:
        plan = world.plans[robot_id]
        return (
            world.robots[robot_id].active_action_ref is None
            and not world.reservations.committed_actions(robot_id, plan.version)
            and all(action.status is ActionStatus.COMPLETED for action in plan.actions)
        )

    def _record_plan(self, task_id: str, old_status: TaskStatus, plan) -> None:
        self.trace.append(
            tick=self.world.tick,
            phase=TickPhase.ADVANCE_TASKS,
            kind=EventKind.PLAN_INSTALLED,
            robot_id=plan.robot_id,
            task_id=task_id,
            details=(("plan_version", plan.version),),
        )
        self.trace.append(
            tick=self.world.tick,
            phase=TickPhase.ADVANCE_TASKS,
            kind=EventKind.TASK_STATUS_CHANGED,
            robot_id=plan.robot_id,
            task_id=task_id,
            details=(
                ("from", old_status.value),
                ("to", self.world.tasks[task_id].status.value),
            ),
        )

    def _advance_tasks(self) -> None:
        before = self.orchestrator.task_phases(self.world)
        self._advance_task_phases()
        self.orchestrator.note_progress(self.world, before)
        self._resume_staged_robots()

    def _resume_staged_robots(self) -> None:
        for robot_id in self.orchestrator.staged_robots:
            if (
                self.deadlock_controller.is_contained(self.world.plans[robot_id])
                or not self._plan_complete(self.world, robot_id)
                or not self.orchestrator.may_resume(self.world, robot_id)
            ):
                continue
            plan = resume_leg(
                self.world,
                robot_id,
                is_traversable=self.is_traversable,
                base_duration_ticks=self.base_action_duration_ticks,
            )
            if isinstance(plan, NoPath):
                raise WorldStateError(f"{robot_id} made room and cannot get back")
            self.orchestrator.record_resumed(robot_id)
            self.trace.append(
                tick=self.world.tick,
                phase=TickPhase.ADVANCE_TASKS,
                kind=EventKind.PLAN_INSTALLED,
                robot_id=robot_id,
                task_id=plan.task_id,
                details=(("plan_version", plan.version), ("resumed", True)),
            )

    def _advance_task_phases(self) -> None:
        assignments = dispatch_pending_tasks(
            self.world,
            is_traversable=self.is_traversable,
        )
        for assignment in assignments:
            self.trace.append(
                tick=self.world.tick,
                phase=TickPhase.ADVANCE_TASKS,
                kind=EventKind.TASK_ASSIGNED,
                robot_id=assignment.robot_id,
                task_id=assignment.task_id,
                details=(("pickup_distance", assignment.pickup_distance),),
            )

        for task_id in sorted(self.world.tasks):
            task = self.world.tasks[task_id]
            if task.status is not TaskStatus.ASSIGNED:
                continue
            plan = start_pickup_leg(
                self.world,
                task_id,
                is_traversable=self.is_traversable,
                base_duration_ticks=self.base_action_duration_ticks,
            )
            if isinstance(plan, NoPath):
                self.trace.append(
                    tick=self.world.tick,
                    phase=TickPhase.ADVANCE_TASKS,
                    kind=EventKind.PLANNING_FAILED,
                    robot_id=task.assigned_robot_id,
                    task_id=task_id,
                    details=(("leg", "pickup"),),
                )
            else:
                self._record_plan(task_id, TaskStatus.ASSIGNED, plan)

        failed_dropoff_plans: set[str] = set()
        progress = True
        while progress:
            progress = False
            for task_id in sorted(self.world.tasks):
                task = self.world.tasks[task_id]
                robot_id = task.assigned_robot_id
                if robot_id is None:
                    continue
                robot = self.world.robots[robot_id]
                if (
                    task.status is TaskStatus.TO_PICKUP
                    and robot.position == task.pickup
                    and self._plan_complete(self.world, robot_id)
                ):
                    plan = self.world.plans[robot_id]
                    self.world.reservations.retire_completed_plan(plan)
                    complete_pickup(self.world, task_id)
                    self.trace.append(
                        tick=self.world.tick,
                        phase=TickPhase.ADVANCE_TASKS,
                        kind=EventKind.TASK_STATUS_CHANGED,
                        robot_id=robot_id,
                        task_id=task_id,
                        details=(("from", "to-pickup"), ("to", "carrying")),
                    )
                    progress = True
                if (
                    task.status is TaskStatus.CARRYING
                    and task_id not in failed_dropoff_plans
                ):
                    plan = start_dropoff_leg(
                        self.world,
                        task_id,
                        is_traversable=self.is_traversable,
                        base_duration_ticks=self.base_action_duration_ticks,
                    )
                    if isinstance(plan, NoPath):
                        failed_dropoff_plans.add(task_id)
                        self.trace.append(
                            tick=self.world.tick,
                            phase=TickPhase.ADVANCE_TASKS,
                            kind=EventKind.PLANNING_FAILED,
                            robot_id=robot_id,
                            task_id=task_id,
                            details=(("leg", "dropoff"),),
                        )
                    else:
                        self._record_plan(task_id, TaskStatus.CARRYING, plan)
                        progress = True
                if (
                    task.status is TaskStatus.TO_DROPOFF
                    and robot.position == task.dropoff
                    and self._plan_complete(self.world, robot_id)
                ):
                    plan = self.world.plans[robot_id]
                    self.world.reservations.retire_completed_plan(plan)
                    complete_dropoff(self.world, task_id)
                    self.trace.append(
                        tick=self.world.tick,
                        phase=TickPhase.ADVANCE_TASKS,
                        kind=EventKind.TASK_STATUS_CHANGED,
                        robot_id=robot_id,
                        task_id=task_id,
                        details=(("from", "to-drop-off"), ("to", "completed")),
                    )
                    progress = True

    def _admit(self) -> None:
        open_plans = [
            plan
            for _, plan in sorted(self.world.plans.items())
            if plan.remaining and not self.deadlock_controller.is_contained(plan)
        ]
        # Ordinary traffic first. A plan is coordinated as long as it still has to
        # wait for another robot's action, and ordinary from then on.
        self._admit_ordinary([p for p in open_plans if not p.is_coordinated])
        self._admit_coordinated([p for p in open_plans if p.is_coordinated])

    def _admit_ordinary(self, plans: list[Plan]) -> None:
        modes = {
            plan.robot_id: (
                "replenish"
                if self.world.reservations.plan_initialized(plan)
                else "initial"
            )
            for plan in plans
        }
        decisions = self.world.reservations.admit_normal_batch(
            plans,
            occupied=self.world.occupied_cells(),
        )
        for robot_id in sorted(decisions):
            decision = decisions[robot_id]
            if not decision.requested_actions and decision.accepted:
                continue
            self.trace.append(
                tick=self.world.tick,
                phase=TickPhase.APPLY_ADMISSION,
                kind=(
                    EventKind.ADMISSION_ACCEPTED
                    if decision.accepted
                    else EventKind.ADMISSION_REJECTED
                ),
                robot_id=robot_id,
                task_id=self.world.plans[robot_id].task_id,
                details=(
                    ("mode", modes[robot_id]),
                    ("safe_prefix_length", decision.safe_prefix_length),
                ),
            )

    def _admit_coordinated(self, plans: list[Plan]) -> None:
        if not plans:
            return
        result = self.world.reservations.admit_recovery_group(
            plans, occupied=self.world.occupied_cells(), tick=self.world.tick
        )
        self.deadlock_controller.record_recovery_admission(result)
        self.trace.append(
            tick=self.world.tick,
            phase=TickPhase.APPLY_ADMISSION,
            kind=EventKind.RECOVERY_ADMISSION_EVALUATED,
            details=(
                ("profile", result.profile.value),
                (
                    "evaluation_order",
                    ",".join(
                        f"{ref.robot_id}@{ref.plan_version}:{ref.action_index}"
                        for ref in result.evaluation_order
                    ),
                ),
            ),
        )
        for robot in result.robots:
            if robot.granted_actions:
                self.trace.append(
                    tick=self.world.tick,
                    phase=TickPhase.APPLY_ADMISSION,
                    kind=EventKind.RECOVERY_PREFIX_GRANTED,
                    robot_id=robot.robot_id,
                    details=(
                        ("granted", len(robot.granted_actions)),
                        (
                            "blocked_reason",
                            robot.blocked_reason.value if robot.blocked_reason else "",
                        ),
                    ),
                )
        if result.has_external_block:
            blockers = sorted(
                {
                    blocker.robot_id
                    for robot in result.robots
                    for blocker in robot.blockers
                    if not blocker.internal
                }
            )
            self.trace.append(
                tick=self.world.tick,
                phase=TickPhase.APPLY_ADMISSION,
                kind=EventKind.RECOVERY_ADMISSION_EXTERNAL_WAIT,
                details=(("blocking_robots", ",".join(blockers)),),
            )

    def _start_actions(self) -> None:
        eligible: list[tuple[str, Action]] = []
        for robot_id, robot in sorted(self.world.robots.items()):
            if robot.active_action_ref is not None or robot_id not in self.world.plans:
                continue
            plan = self.world.plans[robot_id]
            action = next_required_action(plan)
            if action is None or action.status is not ActionStatus.PLANNED:
                continue
            committed = self.world.reservations.committed_actions(
                robot_id,
                plan.version,
            )
            if action.ref not in committed:
                continue
            if self.world.has_unmet_dependency(action):
                continue
            if action.start != robot.position:
                raise WorldStateError(
                    "eligible action does not start at robot position"
                )
            if any(
                action.ref not in self.world.reservations.owners(resource)
                for resource in action.claims
            ):
                raise WorldStateError("eligible action lacks committed resources")
            eligible.append((robot_id, action))

        for robot_id, action in eligible:
            robot = self.world.robots[robot_id]
            extra_ticks = self.delay_schedule.extra_ticks(action.ref)
            action.transition_to(ActionStatus.RUNNING)
            robot.active_action_ref = action.ref
            robot.remaining_ticks = action.duration_ticks + extra_ticks
            self.trace.append(
                tick=self.world.tick,
                phase=TickPhase.START_ACTIONS,
                kind=EventKind.ACTION_STARTED,
                robot_id=robot_id,
                task_id=self.world.plans[robot_id].task_id,
                action_ref=action.ref,
                details=(("extra_delay_ticks", extra_ticks),),
            )
            self.deadlock_controller.record_action_started(action.ref)
        self.world.validate()

    def _preview(self) -> tuple[PreviewAnalysis, DeadlockUpdate]:
        analysis = analyze_preview(self.world)
        for dependency in analysis.dependencies:
            self.trace.append(
                tick=self.world.tick,
                phase=TickPhase.PREVIEW,
                kind=EventKind.PROSPECTIVE_DEPENDENCY,
                robot_id=dependency.waiting_robot_id,
                action_ref=dependency.preview_action_ref,
                details=(
                    ("blocking_robot_id", dependency.blocking_robot_id),
                    ("blocking_plan_version", dependency.blocking_plan_version),
                    ("resource", resource_label(dependency.resource)),
                    ("occupied_blocker", dependency.occupied_blocker),
                ),
            )
        for contention in analysis.contentions:
            self.trace.append(
                tick=self.world.tick,
                phase=TickPhase.PREVIEW,
                kind=EventKind.PREVIEW_CONTENTION,
                details=(
                    ("resource", resource_label(contention.resource)),
                    ("robot_ids", ",".join(contention.robot_ids)),
                ),
            )
        versions = {
            robot_id: robot.plan_version
            for robot_id, robot in self.world.robots.items()
        }
        update = self.deadlock_controller.observe(
            analysis,
            versions,
            obligations={
                (robot_id, awaited.robot_id)
                for robot_id, awaited in self.world.obligations()
            },
            hard_cycles=self.orchestrator.hard_cycles(self.world),
            is_refused=lambda scope: self.orchestrator.is_refused(self.world, scope),
        )
        for observation in update.observations:
            self.trace.append(
                tick=self.world.tick,
                phase=TickPhase.PREVIEW,
                kind=EventKind.PROSPECTIVE_SCC_OBSERVED,
                details=(
                    (
                        "members",
                        self._identity_label(observation.group.trigger_core_identity),
                    ),
                    ("scope", self._identity_label(observation.group.scope_identity)),
                    ("observation_count", observation.count),
                ),
            )
        for group in update.stable:
            self.trace.append(
                tick=self.world.tick,
                phase=TickPhase.PREVIEW,
                kind=EventKind.STABLE_SCC_DETECTED,
                details=(
                    ("members", self._identity_label(group.trigger_core_identity)),
                    ("scope", self._identity_label(group.scope_identity)),
                ),
            )
            self.trace.append(
                tick=self.world.tick,
                phase=TickPhase.PREVIEW,
                kind=EventKind.CONTAINMENT_STARTED,
                details=(
                    ("members", self._identity_label(group.scope_identity)),
                    ("cycle_core", self._identity_label(group.trigger_core_identity)),
                ),
            )
        for group in update.expired:
            self.trace.append(
                tick=self.world.tick,
                phase=TickPhase.PREVIEW,
                kind=EventKind.CANDIDATE_EXPIRED,
                details=(
                    ("members", self._identity_label(group.trigger_core_identity)),
                    ("scope", self._identity_label(group.scope_identity)),
                ),
            )
        for identity in self.deadlock_controller.newly_quiescent(self.world):
            self.trace.append(
                tick=self.world.tick,
                phase=TickPhase.PREVIEW,
                kind=EventKind.QUIESCENCE_REACHED,
                details=(("members", self._identity_label(identity)),),
            )
        for task in self.orchestrator.idle_robots_to_relocate(self.world):
            self.trace.append(
                tick=self.world.tick,
                phase=TickPhase.PREVIEW,
                kind=EventKind.TASK_ASSIGNED,
                robot_id=task.assigned_robot_id,
                task_id=task.id,
                details=(("relocates_idle_robot", True),),
            )
        self._emit_escalations(TickPhase.PREVIEW)
        return analysis, update

    def _emit_escalations(self, phase: TickPhase) -> None:
        for escalation in self.orchestrator.take_new_escalations():
            self.trace.append(
                tick=self.world.tick,
                phase=phase,
                kind=EventKind.RECOVERY_ESCALATED,
                details=(
                    ("reason", escalation.reason.value),
                    ("scope", ",".join(escalation.scope)),
                    (
                        "blockers",
                        ",".join(
                            f"{robot_id}@{cell.row}:{cell.col}"
                            for robot_id, cell in escalation.blockers
                        ),
                    ),
                ),
            )

    @staticmethod
    def _identity_label(identity: CandidateIdentity) -> str:
        return ",".join(
            f"{robot_id}@{plan_version}" for robot_id, plan_version in identity
        )

    def tick(self) -> None:
        if self.task_stream is not None:
            for task in self.task_stream.release_due(self.world):
                self.trace.append(
                    tick=self.world.tick,
                    phase=TickPhase.ADVANCE_TASKS,
                    kind=EventKind.TASK_RELEASED,
                    task_id=task.id,
                    details=(
                        ("pickup_station_id", task.pickup_station_id),
                        ("delivery_station_id", task.delivery_station_id),
                    ),
                )
        self._record("tick-start")
        due = self._complete_due_actions()
        self._record("after-completions")
        self._release_completed(due)
        self._record("after-release")
        self._note_completed_recoveries()
        self._advance_tasks()
        self._emit_invalidation(self.deadlock_controller.refresh(self.world))
        self._record("after-task-advance")
        self._admit()
        self._record("after-admission")
        self._start_actions()
        self._record("after-action-start")
        analysis, update = self._preview()
        self._record(
            "after-preview",
            preview_analysis=analysis,
            deadlock_update=update,
        )
        self._confirm()
        self._record("after-confirmation")
        self._install_recovery_if_ready()
        self._record("after-recovery-install")
        self.deadlock_controller.close_confirmed()
        self.trace.append(
            tick=self.world.tick,
            phase=TickPhase.ADVANCE_TICK,
            kind=EventKind.TICK_ADVANCED,
            details=(("next_tick", self.world.tick + 1),),
        )
        self.world.tick += 1

    def _emit_invalidation(self, invalidated: CandidateIdentity | None) -> None:
        if invalidated is None:
            return
        self.trace.append(
            tick=self.world.tick,
            phase=TickPhase.ADVANCE_TASKS,
            kind=EventKind.CONTAINMENT_INVALIDATED,
            details=(("members", self._identity_label(invalidated)),),
        )

    _OUTCOME_EVENTS = {
        ConfirmationOutcome.CONFIRMED_DEADLOCK: EventKind.HARD_DEADLOCK_CONFIRMED,
        ConfirmationOutcome.UNSUPPORTED_EXTERNAL: EventKind.CONFIRMATION_UNSUPPORTED,
        ConfirmationOutcome.CLEAR: EventKind.CONTAINMENT_CLEARED,
    }

    def _confirm(self) -> None:
        result = self.deadlock_controller.confirm(self.world, self.world.tick)
        if result is None:
            return
        self.trace.append(
            tick=self.world.tick,
            phase=TickPhase.CONFIRM_DEADLOCK,
            kind=EventKind.CONFIRMED_WAIT_FOR_BUILT,
            details=(
                ("members", self._identity_label(result.scope_identity)),
                ("cycle_core", self._identity_label(result.trigger_core_identity)),
                ("outcome", result.outcome.value),
                ("edges", len(result.graph.edges)),
            ),
        )
        self.trace.append(
            tick=self.world.tick,
            phase=TickPhase.CONFIRM_DEADLOCK,
            kind=self._OUTCOME_EVENTS[result.outcome],
            details=(("members", self._identity_label(result.scope_identity)),),
        )
        if result.outcome is ConfirmationOutcome.CONFIRMED_DEADLOCK:
            self._attempt_recovery(result)

    def _attempt_recovery(self, result) -> None:
        """Produce a scoped recovery proposal; installing it is a separate step."""
        incident = ConfirmedRecoveryIncident(
            RecoveryIncidentRef(
                result.trigger_core_identity,
                result.scope_identity,
                self.world.tick,
            ),
            result.graph,
        )
        outcome = self.orchestrator.plan(
            self.world, incident, max_timestep=self.recovery_max_timestep
        )
        self.deadlock_controller.record_recovery(outcome)
        members = self._identity_label(result.scope_identity)
        if isinstance(outcome, RecoveryProposal):
            self.trace.append(
                tick=self.world.tick,
                phase=TickPhase.CONFIRM_DEADLOCK,
                kind=EventKind.RECOVERY_PROPOSAL_READY,
                details=(
                    ("members", members),
                    ("participants", len(outcome.plans)),
                    ("makespan", outcome.solution.makespan),
                    ("solver", outcome.metadata.solver),
                    ("staged", ",".join(outcome.waits_for)),
                ),
            )
        else:
            self.trace.append(
                tick=self.world.tick,
                phase=TickPhase.CONFIRM_DEADLOCK,
                kind=EventKind.RECOVERY_PLANNING_FAILED,
                details=(("members", members), ("reason", outcome.reason.value)),
            )
            self._emit_escalations(TickPhase.CONFIRM_DEADLOCK)

    def _install_recovery_if_ready(self) -> None:
        containment = self.deadlock_controller.containment
        if (
            containment is None
            or containment.recovery_state is not RecoveryState.PROPOSAL_READY
        ):
            return
        proposal = containment.recovery_proposal
        assert proposal is not None
        outcome = commit_recovery_splice(
            self.world, self.deadlock_controller, proposal, tick=self.world.tick
        )
        if isinstance(outcome, RecoveryInstallFailure):
            self.deadlock_controller.record_install_failure(
                outcome, tick=self.world.tick
            )
            self.trace.append(
                tick=self.world.tick,
                phase=TickPhase.INSTALL_RECOVERY,
                kind=EventKind.RECOVERY_INSTALL_FAILED,
                details=(("reason", outcome.reason.value), ("detail", outcome.detail)),
            )
        else:
            self.orchestrator.record_installed(self.world, proposal)
            self.trace.append(
                tick=self.world.tick,
                phase=TickPhase.INSTALL_RECOVERY,
                kind=EventKind.RECOVERY_INSTALL_SUCCEEDED,
                details=(
                    (
                        "versions",
                        self._identity_label(
                            tuple(sorted(outcome.installed_versions.items()))
                        ),
                    ),
                ),
            )

    def _note_completed_recoveries(self) -> None:
        """Report splices whose plans are done. Evidence only: nobody waits for it."""
        while self.deadlock_controller.complete_recovery_if_done(
            self.world, tick=self.world.tick
        ):
            self.trace.append(
                tick=self.world.tick,
                phase=TickPhase.RECOVERY_COMPLETION,
                kind=EventKind.RECOVERY_COMPLETED,
            )
            self._record("after-recovery-completion")
            self.deadlock_controller.forget_completed_recovery()

    def _record(
        self,
        checkpoint: str,
        *,
        preview_analysis: PreviewAnalysis | None = None,
        deadlock_update: DeadlockUpdate | None = None,
    ) -> None:
        if self.recorder is not None:
            self.recorder.record(
                checkpoint=checkpoint,
                world=self.world,
                controller=self.deadlock_controller,
                trace=self.trace,
                preview_analysis=preview_analysis,
                deadlock_update=deadlock_update,
            )
