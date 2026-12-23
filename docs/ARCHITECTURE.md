# System Architecture

## Design principles

1. **Normal operation stays simple.** Single-agent A* and traffic admission are
   the default path. MAPF is paid for only when local coordination is necessary.
2. **Planning and execution are separate.** A collision-free synchronized plan
   is not automatically safe under asynchronous execution.
3. **Simulation state is authoritative.** v0.1 has one authoritative robot
   state. Recovery starts from current simulated positions and committed
   resources, never from an assumed schedule position.
4. **Safety rules are explicit invariants.** They are enforced independently of
   a specific solver or visualization.
5. **The simulation is deterministic.** Asynchrony is modeled through phased
   ticks and independently timed actions, not wall-clock timing or
   nondeterministic threads.
6. **Integrations are adapters.** Solvers, visualizers, and future robot
   interfaces remain outside the domain kernel.

## Conceptual flow

```mermaid
flowchart TD
    Tasks[Continuous tasks] --> Dispatch[Minimal dispatcher]
    Dispatch --> AStar[Single-agent A*]
    AStar --> Traffic[Committed droplet admission]
    Traffic --> Preview[Read-only preview horizon]
    Preview -->|clear| Execute[Asynchronous execution]
    Execute -->|phase complete| Tasks
    Preview -->|future conflict| RiskGraph[Prospective dependency graph]
    RiskGraph --> Stable{Stable cyclic risk?}
    Stable -->|no| Traffic
    Stable -->|yes| Contain[Stop extending affected droplets]
    Contain --> Freeze[Drain to quiescent state]
    Freeze --> Confirm{Confirmed reservation deadlock?}
    Confirm -->|no| Traffic
    Confirm -->|yes| MAPF[Scoped MAPF adapter]
    MAPF --> Compile[Actions + ADG compiler]
    Compile --> Replace[Versioned plan replacement]
    Replace --> Traffic
    Execute --> Trace[Event trace]
    RiskGraph --> Trace
    Confirm --> Trace
    MAPF --> Trace
    Trace --> Replay[Immutable full-snapshot replay]
    Replay --> Inspector[Offline Web Inspector]
```

## Proposed modules

### Domain

Owns stable vocabulary and state transitions:

- `Robot`: current position or in-progress move, nominal motion state, payload
  state, active task, and plan version.
- `Task`: pickup, drop-off, assignee, and the observable phase sequence
  `pending -> assigned -> to-pickup -> carrying -> to-drop-off -> completed`.
  Assignment and pickup transitions are preserved even when a robot begins on
  the pickup cell.
- `Action`: movement or wait, resource claims, dependencies, version, and
  lifecycle state.
- `Plan`: an ordered, versioned set of actions for one robot.
- `Reservation`: resource owner and release condition.

Action identity is deterministic and plan-local: `(robot_id, plan_version,
action_index)`. A robot increments its plan version whenever a validated plan
is installed, including normal task-phase changes. A failed planning attempt
does not consume a version.

The only v0.1 action kinds are `move` and finite `wait`. There is no indefinite
stay action and no blocked action. A completed plan leaves the robot's current
occupancy authoritative. Seeded execution delay extends the progress of the
currently running action and is not inserted into the plan as another action.

During a multi-tick move, the robot's authoritative position remains the source
cell until completion. The source occupancy is retained, while the undirected
edge and target vertex remain committed. Completion atomically transfers
occupancy to the target.

The domain package must not import a solver, renderer, database, or wall clock.

### Task stream and dispatch

Produces deterministic pickup-and-delivery work and assigns idle robots. The
dispatcher deliberately uses a simple policy such as nearest-idle assignment;
dispatch optimization is not part of the project's claim.

The v0.1 dispatcher processes released pending tasks by `(release_tick,
task_id)`. For each task it selects the idle robot with the shortest static A*
path to pickup, breaking equal distances by `robot_id`; unreachable robots are
not candidates. Assignment atomically updates both the task assignee and the
robot's active task.

Task-phase orchestration preserves every declared status. Installing a valid
pickup plan changes `assigned` to `to-pickup`; arrival changes it to `carrying`
and attaches the task payload to the robot. Installing the drop-off plan changes
it to `to-drop-off`; arrival clears the payload and active assignment only when
the task becomes `completed`. A robot already on the pickup cell receives an
empty versioned pickup plan and still passes through each transition. A no-path
result changes neither status nor plan version.

Pickup and drop-off completion use the same quiescence gate: no action may be
running, no committed action may remain, and every action in the current phase
plan must be complete. Task assignment is a `WorldState` aggregate transition;
the dispatcher selects a pair but does not mutate the robot and task
independently.

### Scenario and workload data

Scenario inputs keep static topology and runtime policy separate:

- An ASCII map owns only `floor`, `shelf`, `handoff`, and `delivery` cells.
- A schema-validated scenario owns station identities, initial robots, traffic
  horizons, deterministic delay configuration, dispatcher policy, and task
  generation.
- Lifelong workloads contain explicit bootstrap tasks plus a seeded station-pair
  generator. Experiments still use a finite tick horizon so modes can be
  compared reproducibly.
- The calibrated hero releases `T2` at tick 0, `T1` at tick 5, and `T3` at tick
  12. A shelf at `(11, 7)` directs the three deterministic routes through both
  rows of the lower loop. This setup makes the first stable and contained
  prospective SCC include `R1@2`, `R2@2`, and `R3@2` for K=3, 4, and 5; it does
  not claim that a hard deadlock has been confirmed.

Scenario loading applies JSON parse, Draft 2020-12 schema validation, then
cross-file semantic validation against the ASCII map. Unknown properties are
rejected at runtime, not only in tests. v0.1 bootstrap robots must be empty
because a carrying bootstrap would require an explicit payload task and phase
state. Lifelong task release intervals must be positive. Exact hero routes and
runtime SCC behavior are executable expectations in routing, deadlock, and
replay tests.

### Routing

Provides a single-agent A* implementation or adapter for normal routing. It
returns spatial paths and does not own traffic reservations or execution state.
It considers static traversability only, uses Manhattan distance, returns paths
including both start and goal, and returns a typed no-path result on failure.
Equal-cost choices use the fixed neighbor priority south, west, east, then
north so seeded scenarios remain reproducible.

### Traffic

Traffic separates exclusive motion authority from read-only prediction:

- The committed droplet contains the next `K` route actions. It validates and
  owns their vertex and edge resources, replenishes the rolling frontier, and
  releases completed resources at deterministic tick boundaries.
- Initial acquisition of the committed horizon is atomic. A shorter safe prefix
  may be reported for diagnostics but is not committed and does not authorize
  cruise execution.
- The preview horizon inspects the following `K` actions, giving a total route
  lookahead of `2K`. It creates no reservation and cannot block another robot.
- A preview action that encounters another robot's occupied or committed
  resource records a prospective dependency with the resource and owning plan
  version. Preview-versus-preview overlap is only diagnostic contention.
- When a prospective cycle is contained, traffic stops extending the affected
  droplets while already authorized progress drains to a deterministic stop.

Traffic does not classify deadlocks or invoke MAPF directly.

The initial request means all of the next `min(K, remaining_actions)` actions;
a route ending before `K` is a complete request, while a conflict-shortened
prefix is not. Multiple actions from one plan version may own the same resource
(for example move-then-wait), but another plan version may not.

Admission is batch-oriented. Initial and replenishment requests are collected
against one occupied/committed snapshot; request-vs-request contention is
arbitrated explicitly by `robot_id`, independent of input collection order,
and accepted decisions are committed only after evaluation. Tick completion
first validates that each released action is both `completed` and currently
committed. A later batch then attempts the earliest missing frontier action.
Failed replenishment preserves the remaining committed suffix and retries the
same frontier rather than skipping it. Plan replacement may release only
planned actions and can never release a running edge or target claim.

Preview analysis starts at the first action beyond the committed frontier and
inspects at most `K` actions. Two kinds of plan have no such frontier. An
ordinary plan without its first window is asked for that whole window, because it
is granted completely or not at all. A plan that still has to wait for another
robot's action is only asked what holds it up now; its ADG settles the order
further ahead. The analysis emits immutable evidence containing the waiting
action and plan version, blocking robot and plan version, concrete resource,
blocking committed action references, and whether current occupancy is also a
blocker. A robot may have multiple evidence records and blockers. Preview
claims never enter the ledger; preview-versus-preview overlap produces a
separate contention diagnostic only.

The initial generic stopping-distance model is:

```text
stopping_distance = nominal_speed * reaction_time
                  + nominal_speed^2 / (2 * deceleration)
K = ceil(stopping_distance / cell_size) + safety_margin
preview_horizon = K
total_lookahead = 2K
```

All values are synthetic, documented configuration. No hardware-derived private
curve or parameter is used.

### Deadlock analysis

Deadlock analysis has two deliberately separate stages:

1. Build `robot -> set[blocking_robot]` prospective dependencies when preview
   actions encounter occupied or committed resources, or when an awaited action
   belongs to another robot. A stable cyclic SCC is a
   cyclic risk, not yet a hard deadlock. The SCC is the trigger core; its
   upstream blocked closure is the affected scope that must be contained.
2. Contain the affected scope, let already authorized actions reach quiescence,
   and recompute the required motion-authority claims. The condition becomes a
   hard reservation deadlock only if the circular wait persists and no member
   has committed progress capable of releasing the blocking resource.

Robots need not be physically adjacent. Deadlock is defined by circular
resource ownership and required motion authority under the current plans. Graph
edges carry enough evidence to expire when a resource, owner, or plan version
changes.

The graph algorithm is replaceable. Tarjan's algorithm is an implementation
choice, not a product feature.

A candidate has two explicit, plan-version-scoped identities. The **cyclic
trigger core** is the sorted `(robot_id, current_plan_version)` membership of a
maximal cyclic SCC (size >= 2). The **affected scope** is the core's upstream
blocked closure: because a prospective edge means "waiting robot -> blocking
robot", the scope is every robot with a directed path into the core, found by
reverse-traversing `blocker -> waiters`. Robots that wait *into* the cycle are
not part of the SCC but must be contained with it, so the scope is a superset of
the core. Changing concrete resources or action references changes neither.

One stability observation occurs per preview phase. The default policy threshold
is two consecutive observations and is scenario configurable with a minimum of
one. A change in membership or plan version of **either** the trigger core or the
affected scope resets the old candidate; disappearance also resets it. Action
completion does not reset it directly: the next preview graph determines whether
the same candidate remains.

When a candidate first reaches the threshold, containment freezes the trigger
core that caused the incident and the complete affected scope computed from that
observation, and preserves the core separately for diagnostics. Beginning with
the next tick, every plan in the affected scope stops requesting replenishment;
an upstream blocked robot is contained, not left in normal rolling admission.
Running and already committed actions still start, finish, and release normally.
Containment does not modify position, task, plan, or reservation state and does
not invoke MAPF.

A containment is quiescent only when **every scope member's** plan version is
still current and has no active action, running action, or committed reservation.
Remaining planned actions are preserved. Quiescence is emitted once.

#### Confirmed wait-for graph

A stable prospective SCC is only a cyclic *risk*. Once a containment is
quiescent, confirmation rebuilds an authoritative wait-for graph and decides, one
time, whether that risk is a real reservation deadlock. The two graphs are
deliberately distinct: the prospective graph looks ahead over the preview horizon
during normal traffic, while the confirmed graph is built after quiescence over
the **full affected scope** from each scope member's first unfinished action,
using the same committed-reservation conflict semantics as admission. The
confirmed graph is facts-only evidence — waiting action, required resource,
committed and occupied blockers, awaited actions of other robots, in-scope versus
external blocker, deterministic directed edges, and cyclic SCCs — and carries no
classification field. The confirmed cyclic SCC may be smaller than the
containment scope: an upstream blocked scope member need not belong to the
confirmed cycle.

Classification is separate policy. An internal cycle *anywhere inside the frozen
scope* is a confirmed hard deadlock; every scope member need not be in that
cycle. An acyclic, fully in-scope graph is a cleared false positive: the incident
is released and normal admission resumes on the next tick. A blocker outside the
containment scope is an external dependency: the group waits for somebody else, is
let go, and is observed again.

At most one incident exists at a time, and it is short. It starts when a
candidate becomes stable and ends in the tick in which it is confirmed, whatever
the outcome. It does **not** last until the replacement plans have been carried
out. The next incident may therefore involve the same robots while they are still
under way, and disjoint deadlocks are handled one after the other. The affected
scope also contains every robot that waits, directly or indirectly, for an action
of a member, since replacing a plan must not remove an action somebody waits for.
Active robots outside the scope continue normal admission and execution while
sharing authoritative occupancy and the global reservation ledger.

In the calibrated hero the confirmed cycle is the two-robot `R1 <-> R2`
mutual-occupancy loop while the containment scope is all three robots; `R3` waits
into that cycle and is transitively blocked. The confirmed hard deadlock is
therefore reported over a three-robot scope with a two-robot cycle.

### Recovery orchestration

Coordinates the transition from normal traffic to scoped MAPF recovery:

1. Observe a stable prospective dependency SCC.
2. Select the affected robot set.
3. Stop extending normal-route droplets for those robots.
4. Let already authorized progress reach a well-defined quiescent state.
5. Recompute required claims and confirm a hard reservation deadlock.
6. Snapshot current positions, current phase goals, and relevant obstacles.
7. Call the MAPF adapter for the whole scope. If the scope cannot reach its goals
   together, search a plan that brings one robot to its goal while the others make
   room.
8. Reject invalid or unsupported solutions.
9. Compile valid paths into dependency-aware actions.
10. Bind the proposal to immutable trigger-core, affected-scope, and
    confirmation-tick evidence.
11. Revalidate quiescence, task phase, versions, starts, and ADG, then replace
    every remaining phase route atomically. **The incident ends here.**
12. The replacement plans carry their own ordering. An action that has to wait
    for another robot's action holds an *obligation* until that action completes.

A plan with open obligations is *coordinated* and uses the recovery admission
profile. Once the last one is met, the plan is an ordinary plan again. No
component has to remember which incident it came from.

Atomic K-cell initial admission would reject the hero recovery group: R1's first
action awaits R2's first action, R2's awaits R3's, while R3's third action awaits
R1's second action. The ADG would serialize these moves, but each independent
initial K=3 request reserves future resources without using those dependencies as
admission authority.

The executable milestone selects Option B explicitly:
`RECOVERY_ADG_BOUNDED_PREFIX` is a low-speed action-boundary-stoppable profile,
distinct from atomic `NORMAL_K_CRUISE`. It scans participants in deterministic
prefix layers, permits 0..K contiguous actions per robot, requires cross-robot
predecessors to be completed, and publishes the phase's grants atomically.
Normal admission remains unchanged. This software policy assumes the vehicle
controller can stop at every action boundary under the selected recovery speed;
the repository does not implement or prove physical braking.

`InstalledRecovery` keeps the evidence of a splice after its incident:
`INSTALLED`, `EXECUTING` once one of its actions starts, and `COMPLETED` once each
of its plans has been carried out or replaced again. Nothing waits for these
states.

Plan splice is a group transaction, not a loop of single-robot installs. Before
any mutation, recovery stages the complete affected set, expected current plan
versions, validated replacement plans, and occupancies that must be preserved.
It then validates every version, plan
start, ADG, and reservation change before committing the whole set as one state
transition. Failure leaves every robot, version, occupancy, and reservation
unchanged; a failed candidate consumes no plan version.

The affected scope is exactly the solver and replacement participant set, even
when other robots have active tasks. Those non-participants keep their current
plans and versions and continue `NORMAL_K_CRUISE`. A scoped recovery may wait on
their occupied or committed resources through the shared ledger and retries on
every tick. If the wait becomes mutual, it is a new cyclic risk and starts an
incident of its own. The focused contract is
`docs/architecture/local-scoped-recovery-with-active-nonparticipants.md`.
Normal admission runs before recovery admission on each phased tick. This gives
ordinary traffic admission-order priority and preserves safety, but it does not
guarantee that a coordinated plan is never starved by continuously replenished
normal traffic.

### Recovery across incidents

`RecoveryOrchestrator` holds what a single incident cannot know:

- **Staged robots.** A robot that made room keeps its task and gets a new route to
  its real goal once the robot it made room for has finished its task phase, or as
  soon as it stands in somebody's way itself.
- **Failed attempts.** The same group in the same situation is not planned again.
- **Escalations.** When the kernel cannot help a blocked group, it says why, once,
  and leaves the group alone until its situation changes:
  `goal-unreachable`, `blocked-by-occupancy` (with robot and cell), `impossible`
  (every arrangement was searched), `no-joint-plan` (a bounded search failed,
  which proves nothing), or `no-net-progress` (each member took part in 12
  interventions without finishing a task phase).
- **Idle robots in the way.** An idle robot that others have waited for on two
  consecutive ticks gets a relocation task to the nearest cell that no plan, open
  task, station, or robot needs. It travels like any other robot and is available
  for dispatch again on arrival. If there is no such cell, or with
  `relocate_idle_robots=False`, the block is escalated as `blocked-by-occupancy`.

### MAPF adapter

Defines a narrow solver boundary. Solver-specific configuration, timeouts, and
third-party data structures remain behind the adapter. The domain receives a
validated solution or a typed failure; it never receives a partially trusted
solver result.

The first v0.1 adapter is PIBT. A minimal, unmodified MIT subset of
[pypibt](https://github.com/Kei18/pypibt) is vendored under
`src/mapf_splice/_vendor/pypibt/` at a pinned commit (see
`THIRD_PARTY_NOTICES.md` and the vendored `PROVENANCE.md`); vendoring avoids
pulling upstream's notebook/development dependencies into the runtime, so the
only added requirement is NumPy behind the optional `recovery` extra. The
`mapf_pibt` adapter is the sole module that touches PyPIBT or NumPy: it sorts
participants deterministically, converts project `Cell(row, col)` to PIBT
`(y, x)`, builds the boolean traversability grid, runs the solver with a fixed
seed (default 0) and a bounded max timestep, and independently verifies every
goal is reached before returning project-owned types. A timeout or goals-not-
reached result is `solver-did-not-find-supported-solution`; it does not prove
the instance is unsatisfiable.

`make_way` is the fallback and has no third-party code. For one participant at a
time, closest first, it searches the arrangements in which that robot reaches its
goal while the others step aside. It also covers participants that share a goal.
The search is bounded; only an exhausted search proves that there is no way. Both
solvers first look for ways around robots that are parked outside the scope.

`build_recovery_proposal` is staged read-only and produces a `RecoveryProposal`
bound to one immutable `RecoveryIncidentRef` (trigger core, affected scope,
confirmation tick) — the confirmed containment scope as the agent set (the
cyclic core only triggers recovery), authoritative quiescent starts, current
task-phase goals (or a staging cell, together with the robot it makes room for),
paths re-checked by a solver-independent validator, and new-version ADG plans
compiled through `compile_adg`. It never installs plans, changes versions, or
mutates reservations. `commit_recovery_splice` clones and validates the whole
group before WorldState publishes the version transition in one aggregate swap.
The old suffix is discarded, never appended or rejoined; task identity, payload,
phase, position, and occupancy are preserved.

### ADG compiler and executor

The compiler converts a synchronized MAPF solution into actions with:

- sequential dependencies within each robot plan;
- cross-robot precedence between ordered visits to a shared vertex: the later
  entry depends on the earlier occupant's departure;
- explicit vertex and edge claims;
- cycle validation and rejection of unsupported execution patterns.

The MAPF adapter contract is a set of synchronized position sequences with
stay-at-goal semantics. Before compilation, the solution is rejected if an
action moves more than one grid edge, configurations contain a vertex
collision, transitions contain an opposite-edge swap, or paths have unequal
synchronized lengths. Repeated cells compile to finite wait actions. Trailing
goal waits may be removed after validation because terminal occupancy remains
authoritative. The compiler rejects an ADG cycle rather than attempting to
execute a synchronized rotation that cannot be serialized by these rules.

The executor starts an action only when its plan version is current, all
dependencies are complete, and its claims are valid. Actions may require
different deterministic numbers of ticks, so robots complete independently
without nondeterministic threads.

### Simulation and observability

The simulator owns a deterministic phased tick loop and configured action-delay
schedule. Each tick completes due actions, releases resources, evaluates new
requests from a stable snapshot, starts admitted actions, confirms a quiescent
containment, and records trace output in a fixed order. A read-only recorder
captures full immutable snapshots at eight named checkpoints without advancing
actions or changing reservations.

The schema-versioned replay embeds map topology, authoritative world state,
plans, action authority, reservations, preview evidence, controller state, and
new trace events. The offline Web Inspector is a pure replay consumer: playback
only selects a frame and the browser does not calculate routing, reservations,
dependencies, SCCs, containment, or quiescence. No parallel route or expected-
view fixture participates in this runtime path.

`WorldState` is the one mutable authority for the current tick, robots, tasks,
current plans, and committed reservation ledger. It validates unique occupancy,
bidirectional task assignments, payload consistency, current plan versions, and
reservation ownership. The normal kernel keeps only current state and an
append-only trace. Full history snapshots are created only when the optional
recorder is attached.
An idle robot cannot retain a current plan, active action, payload, or committed
reservation. These aggregate rules are validated before assignment so a failed
dispatch choice cannot leave a one-sided task/robot mutation.

The normal execution tick is fixed as:

1. collect due completions;
2. validate the entire completion batch from one snapshot;
3. atomically apply position transfers and action completion;
4. release completed reservations;
   and discharge the obligations that waited for the completed actions;
5. record splices whose plans are done (evidence only);
6. advance task phases, dispatch, install phase plans, and send staged robots on;
7. collect initial and rolling admission requests;
8. batch-admit ordinary plans with explicit robot-ID arbitration, then
   coordinated plans;
9. collect eligible starts from one snapshot;
10. start every validated action;
11. generate read-only preview evidence;
12. confirm a quiescent containment into the confirmed wait-for graph, plan and
    publish the splice, and end the incident;
13. append events in deterministic order;
14. advance the tick.

While a move runs, the robot position remains the action source and its edge
and target claims stay committed. Completion alone transfers position to the
target and clears the active action. A running action must belong to the current
robot and plan version, be the only running action in that plan, start at the
authoritative position, own all claims, and have completed dependencies.

Injected delay is a pure function of the configured delay seed and
`(robot_id, plan_version, action_index)`. It does not consume a shared random
stream, so adding a robot or changing iteration order cannot alter an existing
action's duration. The append-only trace assigns a global sequence and records
tick, phase, event kind, relevant IDs, and stable details; visualization remains
a consumer rather than a kernel observer.

## Core invariants

The first implementation must encode and test at least these invariants:

1. No simulated vertex is occupied by more than one robot.
2. Two robots cannot traverse the same undirected edge in opposite directions
   during overlapping intervals.
3. A committed resource has one owning plan version.
4. A stale action or completion event cannot mutate a newer plan version.
5. An action cannot start before all dependencies complete.
6. Unexecuted reservations may be released; current occupancy may not be
   released by planning alone.
7. A solver failure leaves affected robots stopped in a diagnosable fail-safe
   state.
8. A preview claim never owns a resource and cannot displace a committed claim.
9. Every open obligation refers to an action of a current plan. A splice that
   would leave one dangling is rejected.
10. An incident never outlives the tick in which it was confirmed.

## Architectural boundary

Bounded lifelong validation attaches the scenario-owned seeded task generator
to this same simulator; it is not a second dispatch or execution authority.
Generation stops at an explicit release tick and the existing phased runtime
drains released work under an absolute bound. A project-owned typed result
distinguishes clean drain, safe bounded horizon, no progress, typed recovery
failure, known unsupported boundaries, invariant failure, and unexpected
exceptions. `WorldState.validate()` remains authoritative; the validation
runner only adds aggregate lifecycle and recovery-scope checks. The completed
contract and checked-in corpus are documented in
`docs/architecture/deterministic-lifelong-validation.md`.

MAPF Splice demonstrates an integration pattern, not a deployable fleet manager.
Future adapters may connect the kernel to real systems, but v0.1 deliberately
keeps persistence, networking, physical geometry, and vendor protocols outside
the architecture.
