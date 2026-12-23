# Recovery ADG bounded-prefix admission

Status: accepted implementation contract for the first executable recovery
milestone. `docs/ARCHITECTURE.md` remains the canonical system architecture;
this focused document owns the detailed recovery-admission algorithm.

## 1. Problem statement

Normal cruise authority atomically acquires `min(K, remaining actions)`. A MAPF
solution instead compiles safety into ADG precedence. In the installed hero
plans for K=3/4/5, ordinary admission reports safe prefixes R1=0, R2=0, R3=2,
rejects all three full windows, and starts no recovery action. Globally allowing
partial initial prefixes was incorrect because it weakened the braking-distance
contract for every normal plan.

## 2. Explicit admission profiles

`NORMAL_K_CRUISE` retains atomic initial K-window admission, diagnostic-only
partial prefixes, and existing rolling replenishment.

`RECOVERY_ADG_BOUNDED_PREFIX` applies to every plan with an open obligation,
that is, with an action that still has to wait for another robot's action. Each
robot may hold a contiguous prefix of 0..K actions; fewer than K is valid. A
phase may grant only a subset of robots, but publishes all grants atomically.
Sparse prefixes are forbidden. This profile assumes the vehicle controller
guarantees action-boundary stoppability under the selected low-speed recovery
profile; arbitrary hardware braking safety is not proven.

## 3. Domain and ownership boundary

The profile follows from the plan alone: `Plan.is_coordinated` is true as long as
one of its remaining actions has an open obligation. `WorldState` discharges
obligations when it applies completions. The dependencies themselves stay in the
plan as evidence. Task names, versions, caller flags, incident state, and solver
metadata never select the profile.

## 4. Request and result types

`admit_recovery_group(plans, occupied=…, tick=…)` takes the coordinated plans.
They may come from different splices. `RecoveryRobotAdmissionResult` contains
robot and version, completed prefix, existing committed prefix, capacity,
candidate frontier, evaluation order, grants, first blocked action/reason, and
resulting prefix. `RecoveryAdmissionResult` contains all robot results, staged
grants, and publication status. All collections are tuples.

`RecoveryBlockedReason` distinguishes unmet cross-robot dependency, occupied
resource, live committed conflict, staged conflict, no capacity, and complete
plan.

## 5. Deterministic layered scan

Robots are scanned in id order, never in mapping or solver order. For A/B/C,
the observable evaluation order is A first extension, B first, C first, A
second, B second, C second, through K layers. Extension numbering is relative
to each live execution/commit frontier.

## 6. Contiguous-prefix invariant

For every robot, derive its sequential completed prefix, live sequential
committed prefix, next frontier, and `K - committed_count`. A blocked candidate
marks that robot blocked for the phase; its later suffix is not evaluated.
Other robots continue. A later tick may reevaluate it.

## 7. Same-robot predecessors

A same-robot predecessor permits staging when completed, live committed, or
staged earlier in this phase. This permits a safe contiguous prefix up to K;
the unified executor still starts actions sequentially.

## 8. Cross-robot predecessors

Only `COMPLETED` satisfies a cross-robot dependency. Staged, live committed,
running, or merely dependency-ready predecessors do not. An unmet predecessor
blocks that robot's suffix for the phase while other robots continue.

## 9. Resource conflicts

Candidates use the ledger's canonical destination-vertex and undirected-edge
claims against authoritative occupancy, live reservations, and earlier staged
grants. Conflict blocks only that robot's suffix for the phase. Existing
same-plan overlap semantics remain canonical.

## 10. Blocking versus hard failure

Ordinary frontier blocking produces a valid zero/short prefix and is evaluated
again on the next tick. Duplicate robots, a completed prefix or live commitments
that are not contiguous, and a prefix longer than K are invariant violations: they
raise `TrafficError` and publish nothing.

## 11. Atomic group publication

The scan operates on a staged owner snapshot. It may yield R1=0, R2=0, R3=2,
but validates the entire phase before one ledger publication. No intermediate
grant is observable and rollback is not the primary mechanism.

## 12. No fixed-point rescan

Blocked robots are not rescanned in a phase. If A0 depends on B0 and B0 is
staged later, A0 stays blocked because B0 is not completed. A is reconsidered
only in a later phase after completion.

## 13. Recovery lifecycle

The incident ends when the splice is published. `InstalledRecovery` then follows
the splice as evidence: `INSTALLED`, `EXECUTING` after its first real
`ACTION_STARTED`, `COMPLETED` once none of its plans is left to carry out. A plan
that has been replaced by a later splice counts as done. Admission, detection, and
task advancement do not read these states. A zero-grant phase is not terminal: a
cycle among coordinated plans is detected like any other.

## 14. Simulator tick order

Ticks complete actions, release reservations, discharge obligations, record
completed splices, and advance tasks. Then ordinary plans are admitted with the
normal profile and coordinated plans with this one. The common executor starts
eligible actions, then preview, confirmation, proposal, and atomic installation
run. First recovery admission normally occurs one tick after installation.

## 15. Unified executor

Recovery uses the ordinary executor for completed-dependency checks, ownership,
position, duration/delay, completion, and release. There is no MAPF-timestep
executor and no ownership bypass.

## 16. Replay and Inspector evidence

Every recovery admission phase records profile, K, participant and layer order,
installed versions, per-robot completed/live prefixes, capacity, frontier,
grants, first block and reason, resulting prefix, group grants, and atomic
outcome. Trace events are `RECOVERY_ADMISSION_EVALUATED`,
`RECOVERY_PREFIX_GRANTED`, and `RECOVERY_ADMISSION_EXTERNAL_WAIT`; ordinary
action events identify installed recovery generations. Inspector renders
proposal, installed, executing, and completed states without deriving policy.

## 17. Safety and liveness claims

Software targets are collision-free vertices/edges, authority before start,
completed dependencies before dependent starts, contiguous bounded prefixes,
unchanged normal admission, atomic recovery grants, and stale-state rejection.
For the supported hero, grants progress as completions release resources and
unlock cross-robot successors until the plans are ordinary again. Physical
braking is an external low-speed action-boundary stoppability assumption.

## 18. Non-goals

This design excludes conditional future ownership/Option A, global normal
partial prefixes, a separate executor, scope changes of a running incident,
concurrent incidents, distributed transactions, and physical braking implementation.
