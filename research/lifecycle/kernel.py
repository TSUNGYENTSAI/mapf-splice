"""Alternative recovery lifecycles on top of the unmodified v0.1 kernel.

Nothing in ``src/`` is patched.  ``LifecycleSimulator`` subclasses the production
simulator and keeps its phase order, ledger, normal admission, executor, solver
adapter, ADG compiler and splice transaction.  Only the question *when does an
incident end, and what may happen next* changes, selected by ``Policy``.

Vocabulary
  obligation   an unmet cross-robot ADG dependency of a current plan
  discharge    dropping a cross-robot dependency once its predecessor COMPLETED
  coordinated  a plan that still has at least one obligation
"""

from __future__ import annotations

from collections import deque
from collections.abc import Iterable
from dataclasses import dataclass, field, replace

from solvers import PORTFOLIOS, compile_group, distances, neighbours, solve_keeper

from mapf_splice.confirm import (
    ConfirmedWaitForGraph,
    affected_scope,
    build_confirmed_wait_for,
    cyclic_components,
)
from mapf_splice.deadlock import (
    ConfirmationOutcome,
    Containment,
    DeadlockController,
    DeadlockUpdate,
    ProspectiveDeadlockGroup,
)
from mapf_splice.domain import (
    Action,
    ActionRef,
    ActionStatus,
    Cell,
    DomainError,
    Plan,
    Task,
)
from mapf_splice.planning import compile_path
from mapf_splice.preview import analyze_preview, preview_actions
from mapf_splice.recovery import (
    ConfirmedRecoveryIncident,
    RecoveryIncidentRef,
    RecoveryPlanningFailure,
    RecoveryPlanSpec,
    RecoveryState,
    ScopedMapfProblem,
    ScopedMapfSolution,
    build_recovery_proposal,
)
from mapf_splice.routing import find_path
from mapf_splice.simulation import DeterministicSimulator
from mapf_splice.tasking import current_phase_goal
from mapf_splice.trace import EventKind, TickPhase
from mapf_splice.world import WorldState

LIVE = (RecoveryState.INSTALLED, RecoveryState.EXECUTING)
YIELD_PREFIX = "Y"  # id prefix of generated yield tasks


@dataclass(frozen=True)
class Policy:
    """One point in the design space.  The defaults reproduce v0.1."""

    name: str
    # When does the incident give its robots back?
    #   goals     every participant finished its phase (v0.1)
    #   deps      no participant has an obligation left
    #   conflict  the originally contested cells were vacated (obligations ignored)
    #   install   at once: obligations live in the plans, not in the incident
    handoff: str = "goals"
    # Replace a live incident by a larger one when its robots join a new cycle.
    union_successor: bool = False
    # After a failed or unsupported attempt: keep holding (v0.1) or let go.
    release_failures: bool = False
    # Let the detector see plans that are still waiting for their first K-window.
    see_first_window: bool = False
    # Coordinated plans enter the detector only once they are really stuck; their
    # look-ahead is full of orderings that the ADG already resolves.
    patient: bool = False
    # Give an idle robot that ends a wait chain a generated yield task.  Without it
    # the wait is escalated as blocked-by-occupancy.
    yield_idle: bool = False
    # None = v0.1 planner and transaction; otherwise a solvers.PORTFOLIOS key, the
    # relaxed ADG compiler and staging of members that cannot go at the same time.
    solver: str | None = None
    # Last resort of that planner: one robot goes, the others make room.
    single_file: bool = True
    # Reference point: contain and replan every robot that has a plan.
    whole_fleet: bool = False
    # Interventions a robot may take part in without finishing a task phase; once
    # every member of a group has used them up the group is escalated.
    budget: int = 12
    # Ticks to wait for the solver before the robots are given back.
    deadline: int | None = None
    # Research-only defects, see the end of this file.
    mutations: frozenset[str] = frozenset()


# --- plan obligations


def cross(action: Action) -> tuple[ActionRef, ...]:
    return tuple(d for d in action.dependencies if d.robot_id != action.ref.robot_id)


def todo(plan: Plan) -> tuple[Action, ...]:
    return tuple(a for a in plan.actions if a.status is not ActionStatus.COMPLETED)


def discharge(world: WorldState) -> int:
    """Forget satisfied cross-robot dependencies.

    COMPLETED is final, so a satisfied dependency can never matter again, while
    its ActionRef becomes dangling as soon as the predecessor's plan is replaced.
    """
    dropped = 0
    for plan in world.plans.values():
        for action in todo(plan):
            keep = tuple(
                d
                for d in action.dependencies
                if d.robot_id == plan.robot_id
                or world.action(d).status is not ActionStatus.COMPLETED
            )
            dropped += len(action.dependencies) - len(keep)
            action.dependencies = keep
    return dropped


def obligations(world: WorldState) -> set[tuple[str, ActionRef]]:
    """(waiting robot, predecessor) for every cross-robot dependency still listed."""
    return {
        (plan.robot_id, d)
        for plan in world.plans.values()
        for action in todo(plan)
        for d in cross(action)
    }


def orphans(world: WorldState) -> set[tuple[str, ActionRef]]:
    """Obligations whose predecessor no longer exists: they can never be met."""
    return {
        (r, d)
        for r, d in obligations(world)
        if d.robot_id not in world.plans
        or world.plans[d.robot_id].version != d.plan_version
    }


# --- who waits for whom


def must_acquire(world: WorldState, plan: Plan) -> tuple[Action, ...]:
    """What the next successful admission of this plan has to contain."""
    rest = todo(plan)
    if not world.reservations.plan_initialized(plan) and not any(map(cross, rest)):
        return rest[: world.reservations.horizon]  # normal first window is atomic
    held = world.reservations.committed_actions(plan.robot_id, plan.version)
    return rest[len(held) : len(held) + 1]


def blockers(world: WorldState, action: Action) -> set[str]:
    found = {d.robot_id for d in cross(action)}
    for conflict in world.reservations.conflicts_for(
        action, occupied=world.occupied_cells()
    ):
        found |= {owner.robot_id for owner in conflict.reserved_by}
        found |= {conflict.occupied_by} - {None}
    return found


def motionless(world: WorldState, robot_id: str) -> bool:
    """Wants to move, but neither moves nor holds authority to move."""
    plan = world.plans.get(robot_id)
    return (
        plan is not None
        and bool(todo(plan))
        and world.robots[robot_id].active_action_ref is None
        and not world.reservations.committed_actions(robot_id, plan.version)
    )


def wait_edges(world: WorldState, robots: Iterable[str]) -> set[tuple[str, str]]:
    return {
        (r, b)
        for r in robots
        if motionless(world, r)
        for action in must_acquire(world, world.plans[r])
        for b in blockers(world, action)
    }


# --- giving up explicitly


@dataclass(frozen=True)
class Escalation:
    """A blocked group the kernel stops working on until its situation changes.

    impossible           every arrangement of the group was visited; no member can
                         reach its goal, wherever the others stand
    no-joint-plan        the bounded search found nothing, which proves nothing
    goal-unreachable     not even alone on the map
    blocked-by-occupancy ``blockers`` are the parked robots and cells to clear
    no-net-progress      the intervention budget is used up
    """

    reason: str
    scope: tuple[str, ...]
    blockers: tuple[tuple[str, tuple[int, int]], ...] = ()


def diagnose(
    world: WorldState, ids: tuple[str, ...], warehouse, proven: bool
) -> Escalation:
    """Cheap necessary conditions, checked per robot and independent of the solver."""
    parked = {
        x.position: r
        for r, x in world.robots.items()
        if r not in ids and (r not in world.plans or not todo(world.plans[r]))
    }
    walled = WalledMap(warehouse, frozenset(parked))
    for r in ids:
        start, goal = world.robots[r].position, current_phase_goal(world, r)
        if start not in distances(goal, warehouse):
            return Escalation("goal-unreachable", (r,))
        if goal in parked or start not in distances(goal, walled):
            route = find_path(start, goal, is_traversable=warehouse.is_traversable)
            found = tuple(
                (parked[c], (c.row, c.col)) for c in route.cells if c in parked
            )
            return Escalation("blocked-by-occupancy", ids, found)
    return Escalation("impossible" if proven else "no-joint-plan", ids)


# --- controller


@dataclass(slots=True)
class LifecycleController(DeadlockController):
    policy: Policy = field(default_factory=lambda: Policy("v0.1"))

    def open(self, core: Iterable[str], scope: Iterable[str], world: WorldState):
        def identity(ids):
            return tuple((r, world.robots[r].plan_version) for r in sorted(ids))

        self._counts.clear()
        self._active = Containment(identity(core), identity(scope))
        return self._active

    def abandon(self) -> None:
        self._release()

    def watch(
        self, edges, closing_edges, world: WorldState, refused=lambda ids: False
    ) -> DeadlockUpdate:
        """observe() on a wait graph that also contains obligations.

        ``closing_edges`` are added when the scope is closed upstream: whoever
        still has an obligation towards a replaced plan must be replaced with it.
        """
        if self._active is not None:
            return DeadlockUpdate((), (), ())
        version = {r: robot.plan_version for r, robot in world.robots.items()}
        current = set()
        for core in cyclic_components(edges):
            scope = affected_scope(edges | closing_edges, core)
            if self.policy.whole_fleet:
                scope = tuple(sorted(world.plans))
            if refused(scope):
                continue
            current.add(
                ProspectiveDeadlockGroup(
                    tuple((r, version[r]) for r in core),
                    tuple((r, version[r]) for r in scope),
                )
            )
        # Robots that already block each other for good come first.  Otherwise a
        # merely prospective candidate with a smaller id can be opened and refuted
        # for ever while the real deadlock behind it is never looked at.
        hard = [set(c) for c in cyclic_components(wait_edges(world, world.plans))]
        if "id-order" in self.policy.mutations:
            hard = []

        def urgency(group):
            core = {r for r, _ in group.trigger_core_identity}
            return (not any(c <= core for c in hard), group)

        self._counts = {
            g: self._counts.get(g, 0) + 1 for g in sorted(current, key=urgency)
        }
        for group, count in self._counts.items():
            if count >= self.stable_scc_observation_threshold:
                self.open(
                    (r for r, _ in group.trigger_core_identity),
                    (r for r, _ in group.scope_identity),
                    world,
                )
                return DeadlockUpdate((), (group,), ())
        return DeadlockUpdate((), (), ())


# --- map view and refuges


@dataclass(frozen=True)
class WalledMap:
    """The warehouse map with some cells closed, e.g. under idle robots."""

    base: object
    closed: frozenset[Cell]

    @property
    def width(self) -> int:
        return self.base.width

    @property
    def height(self) -> int:
        return self.base.height

    def is_traversable(self, cell: Cell) -> bool:
        return cell not in self.closed and self.base.is_traversable(cell)


def refuge(start: Cell, warehouse, closed: set[Cell]) -> Cell | None:
    """Nearest cell outside ``closed``; the way there may cross closed cells."""
    queue, seen = deque([start]), {start}
    while queue:
        cell = queue.popleft()
        if cell not in closed:
            return cell
        for near in neighbours(cell, warehouse):
            if near not in seen:
                seen.add(near)
                queue.append(near)
    return None


def reserved_ground(world: WorldState) -> set[Cell]:
    """Cells that current plans, open tasks or other bodies still need."""
    cells = {a.end for p in world.plans.values() for a in todo(p)}
    for task in world.tasks.values():
        if task.status != "completed":
            cells |= {task.pickup, task.dropoff}
    return cells | {x.position for x in world.robots.values()}


# --- group planning and the splice transaction


@dataclass(frozen=True)
class GroupProposal:
    """Like RecoveryProposal, but a participant may be *staged*: it makes room and
    resumes towards its phase goal once the robot it waits for has arrived."""

    incident_ref: RecoveryIncidentRef
    expected_plan_versions: dict[str, int]
    starts: dict[str, Cell]
    phase_goals: dict[str, Cell]
    goals: dict[str, Cell]
    plans: dict[str, RecoveryPlanSpec]
    solution: ScopedMapfSolution
    solver: str
    waits_for: dict[str, str]  # staged robot -> robot that keeps the shared goal


def plan_group(world, ref, maps, portfolio, max_timestep, single_file=True):
    """(proposal or None, whether it is proven that no member can reach its goal).

    First all members to their goals.  If that fails, or two members want the same
    cell, one member at a time, closest first, while the others end up wherever the
    search puts them.  Each such plan finishes a task phase, so it is progress.
    ``maps`` are tried in order; only the last one, without parked robots, counts for
    the proof.
    """
    ids = tuple(r for r, _ in ref.scope_identity)
    phase = {r: current_phase_goal(world, r) for r in ids}
    starts = {r: world.robots[r].position for r in ids}

    def proposal(solution, goals, name, waits):
        plans = compile_group(
            solution.paths,
            plan_versions={r: v + 1 for r, v in ref.scope_identity},
            task_ids={r: world.robots[r].active_task_id for r in ids},
        )
        specs = {r: RecoveryPlanSpec.from_plan(p) for r, p in plans.items()}
        return GroupProposal(
            ref,
            dict(ref.scope_identity),
            starts,
            phase,
            goals,
            specs,
            solution,
            name,
            waits,
        )

    if len(set(phase.values())) == len(ids):
        for warehouse in maps:
            problem = ScopedMapfProblem(ids, starts, phase, warehouse, max_timestep, 0)
            for name, solve in PORTFOLIOS[portfolio]:
                solution = solve(problem)
                if solution is not None:
                    return proposal(solution, phase, name, {}), False
    if not single_file:
        return None, False

    def far(r):
        return (distances(phase[r], maps[-1]).get(starts[r], 10**6), r)

    proven = True
    for keeper in sorted(ids, key=far):
        for warehouse in maps:
            solution, exhausted = solve_keeper(starts, keeper, phase[keeper], warehouse)
            if solution is not None and solution.makespan <= max_timestep:
                goals = {r: path[-1] for r, path in solution.paths.items()}
                waits = {r: keeper for r in ids if goals[r] != phase[r]}
                return proposal(solution, goals, "keeper", waits), False
            if warehouse is maps[-1]:
                proven = proven and solution is None and exhausted
    return None, proven


def install_group(
    world: WorldState,
    active: Containment | None,
    proposal: GroupProposal,
    *,
    trust: bool = False,
):
    """Freshness checks of commit_recovery_splice, then the production group swap.

    Returns None on success or the reason of the rejection.  ``trust`` is the
    research defect that installs whatever the solver sends.
    """
    if not trust and (active is None or proposal is not active.recovery_proposal):
        return "incident-mismatch"
    for r, version in () if trust else active.scope_identity:
        robot, plan = world.robots[r], world.plans.get(r)
        if plan is None or robot.plan_version != version or plan.version != version:
            return "stale-plan-version"
        if robot.position != proposal.starts[r]:
            return "stale-position"
        if robot.active_action_ref or world.reservations.committed_actions(r, version):
            return "not-quiescent"
        if (
            robot.active_task_id != proposal.plans[r].task_id
            or current_phase_goal(world, r) != proposal.phase_goals[r]
        ):
            return "task-or-phase-changed"
    group = {r: spec.materialize() for r, spec in proposal.plans.items()}
    try:
        world.replace_plan_group(group)
    except DomainError as error:
        return f"invalid-replacement: {error}"
    return None


# --- simulator


@dataclass(slots=True)
class LifecycleSimulator(DeterministicSimulator):
    policy: Policy = field(default_factory=lambda: Policy("v0.1"))
    station_cells: frozenset[Cell] = frozenset()
    solver_latency: int = 0  # ticks between confirmation and installation
    log: list[dict] = field(default_factory=list)
    _attempts: int = field(default=0, init=False)
    _yields: int = field(default=0, init=False)
    _idle_wait: dict[str, int] = field(default_factory=dict, init=False)
    # staged robot -> (robot it made room for, the task phase that one has to finish).
    # Bound to the phase, not to the plan: a keeper that is replanned on its way must
    # not set free the robots that made room for it.  A keeper is never staged itself.
    _staged: dict[str, tuple[str, tuple]] = field(default_factory=dict, init=False)
    # solver results on their way: (arrival tick, plan_group result, its containment)
    _mailbox: list[tuple] = field(default_factory=list, init=False)
    # current escalations and the planner inputs they were raised for
    escalations: dict[tuple[str, ...], Escalation] = field(
        default_factory=dict, init=False
    )
    _refused: dict[tuple[str, ...], tuple] = field(default_factory=dict, init=False)
    # interventions since the robot last finished a task phase
    interventions: dict[str, int] = field(default_factory=dict, init=False)

    @classmethod
    def build(cls, scenario, policy: Policy, *, horizon: int | None = None):
        sim = cls.from_scenario(scenario, committed_horizon=horizon)
        sim.policy = policy
        sim.station_cells = frozenset(scenario.stations.values())
        sim.deadlock_controller = LifecycleController(
            sim.deadlock_controller.stable_scc_observation_threshold, policy=policy
        )
        return sim

    def _note(self, event: str, **details) -> None:
        self.log.append({"tick": self.world.tick, "event": event, **details})

    # -- escalation

    def _inputs(self, ids: tuple[str, ...]) -> tuple:
        """Everything plan_group reads.  Same inputs, same failure: never retry."""
        world = self.world
        return (
            tuple(
                (r, world.robots[r].position, current_phase_goal(world, r)) for r in ids
            ),
            self._parked(ids),
        )

    def _parked(self, ids) -> frozenset[Cell]:
        """Cells of robots outside the group that want nothing: idle or staged."""
        plans, group = self.world.plans, set(ids)
        return frozenset(
            x.position
            for r, x in self.world.robots.items()
            if r not in group and (r not in plans or not todo(plans[r]))
        )

    def _spent(self, ids) -> bool:
        return all(self.interventions.get(r, 0) >= self.policy.budget for r in ids)

    def _is_refused(self, ids: tuple[str, ...]) -> bool:
        if self.policy.solver is None:
            return False
        if self._spent(ids):
            self._escalate(Escalation("no-net-progress", ids))
            return True
        return ids in self._refused and self._refused[ids] == self._inputs(ids)

    def _escalate(self, escalation: Escalation) -> None:
        if self.escalations.get(escalation.scope) != escalation:
            self.escalations[escalation.scope] = escalation
            self._note(
                "escalate",
                reason=escalation.reason,
                scope=list(escalation.scope),
                blockers=escalation.blockers,
            )

    def _count_progress(self, before: dict) -> None:
        for r, phase in self._phases().items():
            if phase != before[r]:
                self.interventions.pop(r, None)
                for scope in [s for s in self.escalations if r in s]:
                    del self.escalations[scope]

    def _phases(self) -> dict:
        tasks = self.world.tasks
        return {
            r: (x.active_task_id, x.active_task_id and tasks[x.active_task_id].status)
            for r, x in self.world.robots.items()
        }

    # -- phase: recovery completion

    def _complete_recovery_if_ready(self) -> None:
        controller, policy = self.deadlock_controller, self.policy
        if policy.handoff != "goals" and "keep-satisfied" not in policy.mutations:
            discharge(self.world)
        active = controller.containment
        if active is not None and active.recovery_state in LIVE:
            ids = tuple(r for r, _ in active.scope_identity)
            if policy.handoff == "deps":
                ready = not any(
                    r in ids
                    and self.world.action(d).status is not ActionStatus.COMPLETED
                    for r, d in obligations(self.world)
                )
            elif policy.handoff == "conflict":
                ready = self._conflict_gone(active)
            else:
                ready = False
            if ready:
                self._note(
                    "handoff",
                    scope=ids,
                    unfinished=sum(bool(todo(self.world.plans[r])) for r in ids),
                )
                controller.abandon()
        # Explicit super: zero-argument super() is unavailable with slots=True.
        DeterministicSimulator._complete_recovery_if_ready(self)

    def _conflict_gone(self, active: Containment) -> bool:
        core = {r for scc in active.confirmed_graph.cyclic_sccs for r in scc}
        for edge in active.confirmed_graph.edges:
            if {edge.waiting_robot_id, edge.blocking_robot_id} <= core:
                cell = getattr(edge.resource, "cell", None)
                if cell == self.world.robots[edge.blocking_robot_id].position:
                    return False
        return True

    # -- phase: task lifecycle

    def _advance_tasks(self) -> None:
        before = self._phases()
        DeterministicSimulator._advance_tasks(self)
        self._count_progress(before)
        self._resume_staged()

    def _resume_staged(self) -> None:
        world = self.world
        phases = self._phases()
        for r, (keeper, phase) in sorted(self._staged.items()):
            plan = world.plans.get(r)
            if plan is None or self.deadlock_controller.is_contained(plan):
                continue
            if not self._plan_complete(world, r) or (
                self.deadlock_controller.is_executing_recovery_plan(plan)
            ):
                continue
            busy = phases[keeper] == phase
            wanted = any(b == r for _, b in wait_edges(world, world.plans))
            if busy and not wanted:
                continue
            route = find_path(
                world.robots[r].position,
                current_phase_goal(world, r),
                is_traversable=self.is_traversable,
            )
            world.reservations.retire_completed_plan(plan)
            world.install_plan(
                compile_path(
                    route.cells,
                    robot_id=r,
                    plan_version=plan.version + 1,
                    task_id=plan.task_id,
                    base_duration_ticks=1,
                )
            )
            del self._staged[r]
            self._note("resume", robot=r)

    # -- phase: admission

    def _admit(self) -> None:
        world, controller = self.world, self.deadlock_controller
        if self.policy.handoff != "install":
            if not self.policy.see_first_window:
                DeterministicSimulator._admit(self)
                return
            # v0.1 raises on a contained plan that never got its first window; that
            # is a normal situation once the detector can see such plans.
            world.reservations.admit_normal_batch(
                [
                    p
                    for _, p in sorted(world.plans.items())
                    if todo(p)
                    and not controller.is_contained(p)
                    and not controller.is_executing_recovery_plan(p)
                ],
                occupied=world.occupied_cells(),
            )
            self._admit_recovery()
            return
        open_plans = [
            plan
            for _, plan in sorted(world.plans.items())
            if todo(plan) and not controller.is_contained(plan)
        ]
        bound = [p for p in open_plans if any(cross(a) for a in todo(p))]
        free = [p for p in open_plans if p not in bound]
        # Same priority as v0.1: ordinary traffic first, coordinated plans second.
        decisions = world.reservations.admit_normal_batch(
            free, occupied=world.occupied_cells()
        )
        for r, decision in decisions.items():
            if decision.requested_actions:
                self.trace.append(
                    tick=world.tick,
                    phase=TickPhase.APPLY_ADMISSION,
                    kind=EventKind.ADMISSION_ACCEPTED
                    if decision.accepted
                    else EventKind.ADMISSION_REJECTED,
                    robot_id=r,
                )
        self._admit_coordinated(bound)

    def _admit_coordinated(self, plans: list[Plan]) -> None:
        """RECOVERY_ADG_BOUNDED_PREFIX without an incident: same layered scan."""
        world, ledger = self.world, self.world.reservations
        occupied = world.occupied_cells()
        owners = {res: set(refs) for res, refs in ledger._owners_by_resource.items()}
        blocked: set[str] = set()
        granted: list[Action] = []
        for _layer in range(ledger.horizon):
            for plan in plans:
                r = plan.robot_id
                mine = sum(a.ref.robot_id == r for a in granted)
                held = len(ledger.committed_actions(r, plan.version)) + mine
                if r in blocked or held >= ledger.horizon:
                    continue
                rest = todo(plan)
                if held >= len(rest):
                    blocked.add(r)
                    continue
                action = rest[held]
                if cross(action) and "ignore-deps" not in self.policy.mutations:
                    blocked.add(r)
                    continue
                if ledger._conflicts_for(action, occupied, owners):
                    blocked.add(r)
                    continue
                ledger._stage((action,), owners)
                granted.append(action)
        ledger._publish_recovery_grants(granted, owners)
        for action in granted:
            ledger._initialized_plans.add(
                (action.ref.robot_id, action.ref.plan_version)
            )

    # -- phase: preview / detection

    def _preview(self):
        world, controller, policy = self.world, self.deadlock_controller, self.policy
        analysis = analyze_preview(world)
        if (
            policy.handoff == "goals"
            and not policy.see_first_window
            and not policy.union_successor
            and not policy.whole_fleet
        ):
            versions = {r: x.plan_version for r, x in world.robots.items()}
            update = controller.observe(analysis, versions)
        else:
            update = self._detect(analysis)
        for group in update.stable:
            self._opened(group.trigger_core_identity, group.scope_identity)
        controller.newly_quiescent(world)
        self._yield_idle_blockers()
        return analysis, update

    def _opened(self, core, scope) -> None:
        self._note("contain", core=[r for r, _ in core], scope=[r for r, _ in scope])
        self.trace.append(
            tick=self.world.tick,
            phase=TickPhase.PREVIEW,
            kind=EventKind.CONTAINMENT_STARTED,
            details=(("members", self._identity_label(scope)),),
        )

    def _detect(self, analysis) -> DeadlockUpdate:
        world, controller, policy = self.world, self.deadlock_controller, self.policy
        bound = {r for r, _ in obligations(world)} if policy.patient else set()
        edges = wait_edges(world, bound) | {
            (d.waiting_robot_id, d.blocking_robot_id)
            for d in analysis.dependencies
            if d.waiting_robot_id not in bound
        }
        for plan in world.plans.values():
            if plan.robot_id in bound:
                continue
            window = preview_actions(world, plan)
            if (
                not world.reservations.plan_initialized(plan)
                and policy.see_first_window
            ):
                window = todo(plan)[: world.reservations.horizon]
                edges |= {
                    (plan.robot_id, b) for a in window for b in blockers(world, a)
                }
            edges |= {(plan.robot_id, d.robot_id) for a in window for d in cross(a)}
        closing = {(r, d.robot_id) for r, d in obligations(world)}
        if "open-scope" in policy.mutations:
            closing = set()
        active = controller.containment
        if (
            policy.union_successor
            and active is not None
            and active.recovery_state in LIVE
        ):
            self._succeed(active)
        return controller.watch(edges, closing, world, self._is_refused)

    def _succeed(self, active: Containment) -> None:
        """Policy D: a live incident whose robots are in a hard cycle grows."""
        world, ids = self.world, {r for r, _ in active.scope_identity}
        edges = wait_edges(world, world.plans)
        cores = [c for c in cyclic_components(edges) if set(c) & ids]
        if cores:
            # Finished participants keep their goal and stay in the group.
            scope = set(affected_scope(edges, cores[0])) | ids
            opened = self.deadlock_controller.open(cores[0], scope, world)
            self._note("supersede", old=sorted(ids))
            self._opened(opened.trigger_core_identity, opened.scope_identity)

    # -- phase: idle robots that end a wait chain

    def _yield_idle_blockers(self) -> None:
        if not self.policy.yield_idle and self.policy.solver is None:
            return
        world = self.world
        idle = {r for r, x in world.robots.items() if x.active_task_id is None}
        waits = wait_edges(world, world.plans)
        blocking = {b for _, b in waits} & idle
        enough = self.deadlock_controller.stable_scc_observation_threshold
        self._idle_wait = {
            r: min(self._idle_wait.get(r, 0) + 1, enough) for r in sorted(blocking)
        }
        for r, count in self._idle_wait.items():
            if count < enough:
                continue
            cell = (
                refuge(
                    world.robots[r].position,
                    self.warehouse_map,
                    reserved_ground(world) | self.station_cells,
                )
                if self.policy.yield_idle
                else None
            )
            if cell is None or self._spent([r]):
                here = world.robots[r].position
                self._escalate(
                    Escalation(
                        "blocked-by-occupancy" if cell is None else "no-net-progress",
                        tuple(sorted({w for w, b in waits if b == r})),
                        ((r, (here.row, here.col)),),
                    )
                )
                continue
            self._yields += 1
            name = f"{YIELD_PREFIX}{self._yields:04d}"
            # v0.1 only moves robots that own a task, so yielding is a task whose
            # pickup and drop-off are the same refuge cell.
            world.tasks[name] = Task(name, cell, cell, world.tick)
            world.assign_task(name, r)
            used = self.interventions.get(r, 0) + 1
            self.interventions = {**self.interventions, r: used}
            self._note("yield", robot=r, to=(cell.row, cell.col))

    # -- phase: confirmation, planning, installation

    def _confirm(self) -> None:
        controller, policy, world = self.deadlock_controller, self.policy, self.world
        extended = policy.handoff != "goals" or policy.see_first_window
        active = controller.containment
        if not extended:
            result = controller.confirm(world, world.tick)
            if result is None:
                return
            graph, outcome = result.graph, result.outcome
        else:
            if active is None or active.state != "quiescent":
                return
            ids = {r for r, _ in active.scope_identity}
            edges = wait_edges(world, ids)
            graph = build_confirmed_wait_for(
                world, active.scope_identity, tick=world.tick
            )
            cores = cyclic_components(edges)
            graph = ConfirmedWaitForGraph(
                graph.scope, graph.captured_at_tick, graph.edges, cores
            )
            outcome = (
                ConfirmationOutcome.CONFIRMED_DEADLOCK
                if cores
                else ConfirmationOutcome.UNSUPPORTED_EXTERNAL
                if any(b not in ids for _, b in edges)
                else ConfirmationOutcome.CLEAR
            )
            active.confirmation_tick, active.outcome = world.tick, outcome
            active.confirmed_graph = graph
            if outcome is ConfirmationOutcome.CONFIRMED_DEADLOCK:
                active.state = type(active.state).CONFIRMED_DEADLOCK
            elif outcome is ConfirmationOutcome.CLEAR:
                controller.abandon()
            else:
                active.state = type(active.state).UNSUPPORTED
        self._note("confirm", outcome=outcome.value)
        if outcome is ConfirmationOutcome.UNSUPPORTED_EXTERNAL:
            if policy.release_failures:
                controller.abandon()
        elif outcome is ConfirmationOutcome.CONFIRMED_DEADLOCK:
            self._plan(active, graph)

    def _plan(self, active: Containment, graph: ConfirmedWaitForGraph) -> None:
        world, controller = self.world, self.deadlock_controller
        incident = ConfirmedRecoveryIncident(
            RecoveryIncidentRef(
                active.trigger_core_identity, active.scope_identity, world.tick
            ),
            graph,
        )
        maps = [self.warehouse_map]
        if self.policy.yield_idle:
            # Prefer a solution around robots that stay where they are; otherwise plan
            # through them and let them move once somebody is really waiting.
            parked = self._parked(r for r, _ in active.scope_identity)
            maps.insert(0, WalledMap(self.warehouse_map, parked))
        if self.policy.solver is not None:
            result = plan_group(
                world,
                incident.ref,
                maps,
                self.policy.solver,
                self.recovery_max_timestep,
                self.policy.single_file,
            )
            # The solver works on this snapshot; its answer arrives later.
            self._mailbox.append((world.tick + self._latency(), result, active))
            return
        outcome = None
        for candidate in maps:
            outcome = build_recovery_proposal(
                world,
                incident,
                candidate,
                seed=self._attempts,
                max_timestep=self.recovery_max_timestep,
            )
            if not isinstance(outcome, RecoveryPlanningFailure):
                break
        controller.record_recovery(outcome)
        if isinstance(outcome, RecoveryPlanningFailure):
            self._planning_failed(active, outcome.reason.value)
        else:
            self._note(
                "proposal", solver="pibt", staged=[], makespan=outcome.solution.makespan
            )

    def _latency(self) -> int:
        return self.solver_latency

    def _planning_failed(
        self, active: Containment, reason: str, proven: bool = False
    ) -> None:
        ids = tuple(r for r, _ in active.scope_identity)
        self._note("planning-failed", reason=reason, scope=list(ids))
        if self.policy.solver is not None:
            self._refused[ids] = self._inputs(ids)
            self._escalate(diagnose(self.world, ids, self.warehouse_map, proven))
        if self.policy.release_failures:
            self._attempts += 1  # the next attempt uses another solver seed
            self.deadlock_controller.abandon()

    def _install_recovery_if_ready(self) -> None:
        active, tick = self.deadlock_controller.containment, self.world.tick
        if self.policy.solver is not None:
            due = [m for m in self._mailbox if m[0] <= tick]
            self._mailbox = [m for m in self._mailbox if m[0] > tick]
            for _, answer, asked_for in due:
                self._receive(answer, asked_for)
            active, limit = self.deadlock_controller.containment, self.policy.deadline
            if (
                active is not None
                and limit is not None
                and active.recovery_state is RecoveryState.NOT_ATTEMPTED
                and active.confirmation_tick is not None
                and tick >= active.confirmation_tick + limit
            ):
                self._note(
                    "solver-deadline", scope=[r for r, _ in active.scope_identity]
                )
                self.deadlock_controller.abandon()
            return
        if (
            active is None
            or active.recovery_state is not RecoveryState.PROPOSAL_READY
            or tick < active.confirmation_tick + self.solver_latency
        ):
            return
        scope = [r for r, _ in active.scope_identity]
        DeterministicSimulator._install_recovery_if_ready(self)
        if active.recovery_state is RecoveryState.INSTALLED:
            self._note("install", scope=scope)
            if self.policy.handoff == "install":
                self.deadlock_controller.abandon()
        else:
            self._note(
                "install-failed",
                scope=scope,
                reason=active.recovery_install_failure.reason.value,
            )
            if self.policy.release_failures:
                self.deadlock_controller.abandon()

    def _receive(self, answer: tuple, asked_for: Containment) -> None:
        """A solver answer.  Only the incident that asked for it may use it."""
        proposal, proven = answer
        world, controller = self.world, self.deadlock_controller
        active, trust = controller.containment, "trust-solver" in self.policy.mutations
        if active is not asked_for and not trust:
            self._note(
                "late-result",
                reason="incident-mismatch",
                scope=[r for r, _ in asked_for.scope_identity],
            )
            return
        if proposal is None:
            if active is asked_for:
                active.recovery_state = RecoveryState.UNSUPPORTED_OR_FAILED
                self._planning_failed(active, "no-solution", proven)
            return
        if active is asked_for:
            active.recovery_proposal = proposal
            active.recovery_state = RecoveryState.PROPOSAL_READY
        self._note(
            "proposal",
            solver=proposal.solver,
            makespan=proposal.solution.makespan,
            staged=sorted(proposal.waits_for),
            problem=[
                (r, (at.row, at.col), (to.row, to.col))
                for r, at, to in (
                    (r, proposal.starts[r], proposal.phase_goals[r])
                    for r in sorted(proposal.starts)
                )
            ],
        )
        scope = sorted(proposal.expected_plan_versions)
        reason = install_group(world, active, proposal, trust=trust)
        if reason is not None:
            self._note("install-failed", scope=scope, reason=reason)
            if active is asked_for:
                active.recovery_state = RecoveryState.INSTALL_FAILED
                if self.policy.release_failures:
                    controller.abandon()
            return
        for r in scope:
            self._staged.pop(r, None)
            self.interventions[r] = self.interventions.get(r, 0) + 1
        phases, waits = self._phases(), proposal.waits_for
        for r, (keeper, _) in list(self._staged.items()):
            if keeper in waits:  # it has to make room now, so wait for its keeper
                self._staged[r] = (waits[keeper], phases[waits[keeper]])
        for r, keeper in waits.items():
            self._staged[r] = (keeper, phases[keeper])
        self._note("install", scope=scope)
        if active is not asked_for:
            return
        controller.record_install_success(
            {r: v + 1 for r, v in active.scope_identity}, tick=world.tick
        )
        if self.policy.handoff == "install":
            controller.abandon()


# --- the compared policies

SUPPORT = {"release_failures": True, "see_first_window": True, "yield_idle": True}
PLANNER = {"solver": "pibt"}

HANDOFFS = {
    "A": {},
    "B": {"handoff": "deps"},
    "C": {"handoff": "conflict"},
    "D": {"handoff": "deps", "union_successor": True},
    "E": {"handoff": "install"},
    "F": {"handoff": "install", "patient": True},
    "G": {"handoff": "install", "patient": True, "whole_fleet": True},
}
# "A"  handoff rule alone; "A+" with failure release, first-window visibility and
# yielding; "A++" also with the solver portfolio and staging.
POLICIES = {
    name + suffix: Policy(name + suffix, **rule, **extra)
    for name, rule in HANDOFFS.items()
    for suffix, extra in (("", {}), ("+", SUPPORT), ("++", SUPPORT | PLANNER))
}
RECOMMENDED = POLICIES["F++"]


def variant(name: str, **change) -> None:
    POLICIES[name] = replace(RECOMMENDED, name=name, **change)


# The recommended policy with one mechanism taken away ...
variant("F++ -handoff", handoff="goals")
variant("F++ -patience", patient=False)
variant("F++ -failure-release", release_failures=False)
variant("F++ -first-window", see_first_window=False)
variant("F++ -yield", yield_idle=False)
variant("F++ -planner", solver=None)
variant("F++ -pibt", solver="none")
variant("F++ -single-file", single_file=False)
# ... or with one deliberate defect.
for _mutation in (
    "keep-satisfied",
    "open-scope",
    "ignore-deps",
    "id-order",
    "trust-solver",
):
    variant(f"F++ !{_mutation}", mutations=frozenset({_mutation}))
