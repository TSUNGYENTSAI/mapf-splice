# Changelog

All notable changes to MAPF Splice are documented in this file.

## 0.2.1 - 2026-12-23

The kernel is unchanged.

- Story B names the robots outside the affected scope in every frame. Before, it said
  "none recorded" until the deadlock was confirmed, although R4 was at work.
- Story media are recorded with twice the pixels (2880 × 1620 for MP4 and WebM).
- The README is a short front page; details are in the linked documents.

## 0.2.0 - 2026-12-23

A recovery incident now ends when its splice is published.

### Changed

- An incident no longer lasts until all of its robots have reached their goals.
  Waiting for another robot's action is an obligation of the plan. While an
  incident was open, v0.1.0 could not see any other deadlock; two robots that met
  head-on during a recovery stayed there for ever.
- Coordinated admission is chosen by open obligations instead of by incident, and
  may serve plans of several splices at once.
- Recovery completion is evidence only (`InstalledRecovery`). Nothing waits for it.
- A plan that never got its first window takes part in deadlock detection.
- A lifelong run no longer ends at the first failed recovery, but when nothing
  moves any more. The `three-robot-*` validation cases finish at other ticks than
  in 0.1.0.

### Added

- Fallback planning that brings one robot to its goal while the others make room,
  also when two robots share a goal.
- Typed escalations (`recovery-escalated`) for blocked groups the kernel cannot
  help, instead of a silent wait.
- An idle robot that blocks others is moved to a nearby free cell. Switch it off
  with `relocate_idle_robots=False`.

- Story G and the `four-robot-successive-recoveries` case: a second recovery while
  the first group is still driving, and an idle robot that makes room.
- `extra_tasks` in validation configs. `four-robot-nonparticipant` uses it to keep R4
  busy during the whole recovery; before, R4 was done two ticks after the splice.

### Removed

- `RecoveryAdmissionRequest`, `RecoveryAdmissionError`, and the recovery states
  and events for failed and stalled admission. A stall is now detected and
  recovered like any other deadlock; an inconsistent ledger raises `TrafficError`.

## 0.1.0 - 2026-08-21

First public reference release:

- deterministic lifelong AMR task, routing, traffic, and replay kernel;
- prospective dependency detection followed by containment and authoritative
  deadlock confirmation;
- scoped PIBT recovery compiled into executable actions and an Action
  Dependency Graph;
- incident-bound, atomic multi-robot plan replacement with active
  non-participants sharing the global traffic authority;
- reproducible validation cases and six replay-backed Story Displays; and
- offline Web Inspector, frozen media pipeline, and executable invariant tests.

The release is a reference architecture and validation corpus, not a production
fleet-management product or a physical-safety claim.
