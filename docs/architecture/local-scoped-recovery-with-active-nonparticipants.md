# Local scoped recovery with active non-participants

Status: completed. `docs/ARCHITECTURE.md` remains the canonical system
architecture. This document owns the detailed boundary between one local
recovery incident and unrelated active traffic.

## 1. Trigger core, affected scope, and participants

The trigger core is the plan-version-scoped cyclic SCC whose stable prospective
evidence starts containment. The affected scope is that core's frozen upstream
blocked closure, including every robot that waits for an action of a member. The
confirmed incident records both identities and its
confirmation tick.

The affected scope is exactly the MAPF participant set. It is neither reduced to
the confirmed SCC nor expanded to all active robots. `build_recovery_proposal`
does not rediscover, enlarge, or normalize it. Active and idle robots outside the
scope are non-participants and are absent from starts, goals, solver paths,
expected versions, and replacement plans. The planner only knows where robots
without work are parked, so that it can prefer ways around them.

## 2. Controller ownership

The single active `DeadlockController` incident owns containment until the splice
is published. Scope plans stop normal replenishment while contained. The incident
ends in the tick of its confirmation: with the splice, with a typed failure, or
because there is no deadlock. Non-participant plans remain ordinary
`NORMAL_K_CRUISE` plans throughout and may advance tasks, acquire authority,
start, complete, and release actions.

After the splice nobody owns the replaced plans collectively. An action that has
to wait for another robot's action carries an obligation. Plans with open
obligations use `RECOVERY_ADG_BOUNDED_PREFIX`; without one they are ordinary
plans. Plans from different splices may be coordinated at the same time and are
admitted together. Incidents themselves remain sequential: there is never more
than one.

## 3. Replacement and version boundary

Proposal generation is read-only. Installation validates the complete affected
group before one aggregate publication and replaces only those plan versions
from `v` to `v+1`. Robot position, task, task phase, payload, and occupancy are
preserved. Non-participant robots, tasks, plans, and versions are not members of
the transaction. Failure changes neither participant nor non-participant state.
`WorldState` rejects a replacement that would leave another robot waiting for an
action that no longer exists.

## 4. Local planning, global safety arbitration

MAPF deliberately omits non-participants, so its synchronized collision checks
apply only to the affected scope. Runtime safety remains global: normal and
recovery admission use the same authoritative occupied-cell snapshot, the same
`CommittedReservationLedger`, the same vertex and undirected-edge claims, the
same completion/release phases, and the same executor. There is no isolated
recovery occupancy or ledger and recovery has no reservation bypass.

Admission remains deterministic. Normal requests retain their existing
robot-id-ordered atomic K-window semantics. Recovery retains its deterministic
layered scan, contiguous prefixes of at most K, and aggregate publication.
Normal admission is evaluated first on every phased tick, so non-participant
traffic has admission-order priority. This is safe but may starve a coordinated
plan under continuous normal replenishment; fairness is not claimed. If a
participant and a non-participant block each other, that is a new cyclic risk and
starts the next incident as soon as it is stable.

## 5. Action dependency model

For every action after index zero, `compile_adg` adds the previous action in the
same robot plan as a natural predecessor. Shared-vertex serialization may add
zero or more cross-robot predecessors. Dependencies are collected in sets and
stored as sorted tuples, so they are deterministic and duplicate-free. Adding
cross-robot ordering never removes or replaces the natural chain.

Recovery admission interprets predecessors as follows:

- a same-robot predecessor is admissible when completed, already committed in
  the same live recovery generation, or staged earlier in this admission phase;
- a cross-robot predecessor is admissible only when completed. Staged,
  committed, running, or merely dependency-ready state is insufficient.

Admission grants authority but does not execute an action. The unified ordinary
executor starts an action only after every same-robot and cross-robot dependency
is completed and the action owns all required resources.

## 6. Waiting, new deadlocks, and giving up

A frontier may conflict with occupancy or a claim of another robot, or wait for
its action. Both are evaluated again on every tick; neither is an invalid plan.
There is no terminal stalled state. Four things can come of a wait:

- it resolves itself;
- it is part of a cycle, which preview analysis reports and the next incident
  replaces;
- it leads to an idle robot, which is moved aside or, if that is switched off or
  impossible, escalated as `blocked-by-occupancy`;
- the planner fails on it, or replanning brings no net progress, which is
  escalated.

Stale generations, malformed dependencies, non-contiguous commitments, and
reservation corruption are invariant violations and raise an error.

## 7. Blocking evidence

For each first blocked frontier, the admission result records the action,
blocking reason, concrete resource, blocker robot ids, blocker action refs, and
whether each blocker is internal. Internal means that the plan already awaits it
or that it is coordinated itself.

## 8. Replay and Inspector evidence

Replay snapshots expose trigger core, affected scope, participants, active
non-participants, admission profile, completed/live/staged recovery prefixes,
blocked frontier and resource, blocker robot/action and internal/external
classification, external wait, escalations, lifecycle, and frame-local
normal/recovery starts and completions. Ordering is explicit and deterministic.
The Inspector renders this evidence and derives no scope, dependency, or blocker
policy in JavaScript.

## 9. Acceptance tests

- ADG tests protect the natural predecessor plus additive, sorted, deduplicated
  cross-robot dependencies and completed-only executor behavior.
- Proposal and installation tests use more active robots than the affected
  scope and prove exact participant coverage and untouched non-participants.
- Integration tests prove non-participant normal progress during containment and
  recovery while all robots share global resource arbitration. The checked-in
  `compact-four-robot` scenario keeps R4 active from tick 0 across containment,
  proposal generation, atomic splice, and recovery completion.
- External-block tests prove retry and later recovery progress after release; a
  tampered dependency cycle is recovered as an incident of its own.
- Lifecycle tests prove that a second incident may start before the first goals
  are reached, that no incident outlives its confirmation tick, that a splice
  cannot orphan an awaited action, and that every unresolved block is escalated.
- Replay/schema/Inspector and K=3/4/5 plus delayed recovery regressions remain
  executable acceptance evidence.

## 10. Non-goals

Concurrent incidents, global MAPF, expansion of a running incident, recovery
priority over existing authority, a
second executor, conditional future ownership, physical braking, guaranteed
liveness, networking, persistence, ROS, vendor protocols, and solver portfolios
remain outside v0.1.
