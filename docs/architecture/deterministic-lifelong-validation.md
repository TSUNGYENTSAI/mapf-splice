# Deterministic lifelong validation on fixed topologies

Status: completed. `docs/ARCHITECTURE.md` remains the canonical system
architecture. This document owns the bounded validation contract for the final
non-UI v0.1 milestone.

## 1. Purpose and fixed topologies

The milestone verifies repeated dispatch, pickup/drop-off lifecycles, increasing
plan generations, deterministic delays, sequential recovery incidents, and
shared traffic authority over a bounded run. It uses only the checked-in
`compact-three-robot` hero topology and `compact-four-robot` active
non-participant topology. Map cells, stations, and initial robot positions are
never randomized.

## 2. Seeded workload

The existing scenario `task_stream` remains authoritative. Bootstrap tasks are
loaded unchanged. The configured generator supplies pickup and delivery station
sets plus an inclusive release-interval range. A project-owned deterministic
generator uses an explicit workload seed for station-pair and interval choices,
emits ordered nonnegative release ticks, and assigns stable unique task ids.
Pickup and delivery must differ as cells and every generated pair must have a
static route. The existing delay schedule remains independently controlled by
its seed, probability, and extra-tick range.

## 3. Bounded release and drain

Generated tasks are materialized only through `release_until_tick`, inclusive.
After that boundary no new work is created. The simulator continues for at most
the configured drain ticks (and always under an absolute final tick bound). A
drained run has every released task completed; all robots idle; no plans,
running actions, reservations, active containment, or active recovery incident.
Completed `Task.assigned_robot_id` is intentionally retained as historical
provenance; it is harmless only because no robot points back to that task and no
plan, payload, action, or reservation remains active.

## 4. Progress and watchdog

Production trace events define observable progress: task release, assignment or
status change, plan installation, action start/completion, recovery
installation, and granted authority. Detecting, containing, or refuting a
deadlock is not progress, because it can go on for ever without moving a robot.
Reservation-frontier progress is represented by accepted admission or
recovery-prefix grants. A future release, a running multi-tick action, or a
deterministic delay is legitimate waiting and does not expire the watchdog. The
runner records the last progress tick, maximum and current no-progress
intervals, and final blocking evidence.

## 5. Typed termination

Every run ends as exactly one of:

- `COMPLETED_AND_DRAINED`: all released work and aggregate authority drained.
- `HORIZON_REACHED_SAFE`: bounded stress horizon ended in a valid world.
- `NO_PROGRESS_TIMEOUT`: no production progress within the configured bound, and
  no explanation. This would be a defect.
- `SAFE_RECOVERY_FAILURE`: no production progress within the configured bound, and
  the kernel has escalated the reason. One failed attempt does not end a run: the
  rest of the fleet may go on, or change the situation.
- `INVARIANT_VIOLATION`: project-owned validation rejected aggregate state.
- `UNHANDLED_EXCEPTION`: an exception escaped the supported runtime paths.

Timeout is diagnostic rather than automatically equivalent to an invariant
failure. Supported draining acceptance cases must finish
`COMPLETED_AND_DRAINED`.

## 6. Safety and consistency invariants

`WorldState.validate()` remains authoritative for occupancy, task/robot and
payload consistency, current plan generations, running-action ownership,
reservation validity, and dependency completion. Validation checkpoints also
require completed tasks to be unassigned, completed actions to own no claims,
idle robots to own no execution state, recovery participants to equal the frozen
affected scope, non-participants to remain outside proposal/splice generations,
and released incidents to retain no live installed-generation authority.
Sequential incidents must have distinct immutable incident identities.

## 7. Acceptance corpus

Checked-in configurations cover: the K=3 three-robot lifelong baseline; K=4 and
K=5 horizon variants; nonzero deterministic delay and exact rerun equality; the
four-robot case where R4 is active before containment and remains outside the
three-robot recovery; production-stream sequential recovery lifecycles; and
a production-faithful typed safe recovery failure. Tests use public runtime APIs,
bounded loops, and no private ledger/controller mutation.

## 8. Diagnostic and failure artifacts

Each run may write `config.json`, `summary.json`, and `replay.json`. A run that
misses its expected outcome also writes `failure.json` with classification and
tick, last progress, active robot/task state, generations, running actions,
committed reservations, containment/recovery state, stable blocker evidence,
and exception type/message where applicable. JSON uses sorted project-owned
representations; arbitrary object `repr` is not an interchange format. Generated
run artifacts are not checked in.

## 9. Non-goals and unsupported boundaries

This contract does not claim random/procedural topology robustness, general
fuzzing, fairness, starvation freedom, global liveness, concurrent incidents,
expansion of a running incident, global MAPF, rule-based comparison, performance
benchmarking, failure minimization, or production safety. Normal-first admission
starvation remains possible and would be diagnosed by the watchdog.

## 10. Verified corpus and reproduction

All supported cases use workload seed `12` and delay seed `7719`. The baseline,
K variants, and four-robot case have zero delay probability. The delayed case
uses probability `0.35` and one to three extra ticks. Generated release stops at
tick 35. The selected stream creates sequential recovery incidents through
ordinary task dispatch and runtime observation; no controller state is reset.

Both four-robot cases add one task to the scenario with `extra_tasks`. In
`four-robot-nonparticipant` it keeps R4 at work far away from the recovery. In
`four-robot-successive-recoveries` it leads R4 into R1 while the robots of the first
splice are still driving. v0.1.0 stops for good in that run: nothing moves after tick
33.

The three-robot cases need idle-robot relocation: R3 finishes on D2, the station
that R1's next task needs, and has nothing else to do. With
`"relocate_idle_robots": false` in the config the same runs stop with 4/5 tasks and
report R3 on that cell. In v0.1.0 they
drained without it only because the first incident held R3 back until all three
robots had arrived, which changed who got the next task.

Run one case with:

```console
uv run mapf-splice-lifelong \
  --config validation/lifelong/three-robot-k3.json \
  --output artifacts/lifelong-validation/three-robot-k3
```

Replace the config name with `three-robot-k4`, `three-robot-k5`,
`three-robot-delayed`, `four-robot-nonparticipant`,
`four-robot-successive-recoveries`, or `safe-solver-failure`.
The checked-in corpus verified these outcomes:

| Case | Final tick | Tasks | Recoveries | Termination |
| --- | ---: | ---: | ---: | --- |
| three-robot K=3 | 76 | 5/5 | 3/3 | `COMPLETED_AND_DRAINED` |
| three-robot K=4 | 77 | 5/5 | 3/3 | `COMPLETED_AND_DRAINED` |
| three-robot K=5 | 77 | 5/5 | 3/3 | `COMPLETED_AND_DRAINED` |
| deterministic delay | 108 | 5/5 | 2/2 | `COMPLETED_AND_DRAINED` |
| four-robot non-participant | 45 | 5/5 | 1/1 | `COMPLETED_AND_DRAINED` |
| four-robot successive recoveries | 50 | 5/5 | 2/2 | `COMPLETED_AND_DRAINED` |
| solver max-timestep failure | 116 | 0/5 | 0/0 | `SAFE_RECOVERY_FAILURE` |

Every row completed with zero aggregate invariant violations. Two independent
runs of the delayed config produced byte-identical `summary.json` and
`replay.json`. The failure case uses the production planner's existing bounded
`max_timestep` input (`1`) and preserves zero installed recovery generations.

### Random workloads on the four-robot topology

`random-k3-four-recoveries-seed1043.json` with workload seeds 1000 to 1099, once
with each kernel:

| Kernel | Drained | Stopped with a reason | Otherwise | Tasks |
| --- | ---: | ---: | ---: | ---: |
| v0.1.0 | 1 | 7 | 92 | 551/1249 |
| current, default | 100 | 0 | 0 | 1353/1353 |
| current, `relocate_idle_robots` off | 21 | 79 | 0 | 1258/1353 |

The generator holds tasks back while too many are pending, so a kernel that
finishes less is also asked for less. No run violated an invariant. This is one
topology with four robots, not a liveness proof.
