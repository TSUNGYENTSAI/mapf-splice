# Checkpoint (resume from here)

HEAD 2baaa7c, `git diff HEAD` empty. Untracked: `mapf-local-recovery/` (the user's packet), `research/`.

Done
- Packet reproduced: handoff.txt, scope.txt, observed.txt, seeded.csv, controlled.csv all identical.
- kernel.py (policies A-G, ablations, defects), solvers.py, runner.py; development-seed results in the summary of the session.
- specs/Lifecycle.tla + model.py: oracle closes; F passes safety with arbitrary scopes, finite work under durations {1,2}
  (instances 341, 524, 900), endless traffic of any one robot (524, 611, 900, 915); A, B freeze; open-scope and
  no-quiescence are caught.

Next (from RESEARCH.md)
1. typed escalation, retry memo, intervention budget; observation-only mode; frozen task lists; event adapter
2. held-out maps: passing space, single-access station, disjoint recovery, infeasible, negative control
3. specs/Handoff.tla: A and B with a shared member, outsider, stale callbacks, disjoint groups
4. tests, patch for ADMISSION_STALLED, 96 + 300 replay, evaluation, README (zh-Hant), decisions per change

Update 2
- kernel: Escalation, retry memo, intervention budget, solver mailbox with deadline; adapter.py (Plant), observe.py; frozen task lists.
- 96 cases: A 16, F alone 30 (all 36 mutual waits gone, 66 idle blockers left), A++ 60, D++/E++/F++ 96. 300 seeds: A 16, A++ 72, B++ 298, D++/E++/F++ 300.
- Handoff.tla: baseline passes, six mutants caught, silent solver needs a deadline. (scratchpad h1.py -> move into checks.py)
- Held-out maps written, only loading was tested: passing-bay, single-access, two-lanes, no-passing, open-floor.
Next: conformance, checks.py, tests, freeze kernel, criteria file, held-out evaluation, patch, README.
8bea663f92a840d9  research/lifecycle/kernel.py
13174587ca355106  research/lifecycle/solvers.py
1df0b10dbe463426  research/lifecycle/adapter.py
dc500b3ff8dc68ba  research/lifecycle/runner.py
- criteria frozen in evaluate.py before the first held-out run
b3e6e6c6e06bb2fb  research/lifecycle/kernel.py
59f5b3785d479063  research/lifecycle/solvers.py
1df0b10dbe463426  research/lifecycle/adapter.py
03996a4cb41e1dcf  research/lifecycle/runner.py
- second version frozen; held-out seeds 20000+
fc4e0334e8ef5aaf  research/lifecycle/kernel.py
f90975255d80a389  research/lifecycle/solvers.py
1df0b10dbe463426  research/lifecycle/adapter.py
3326e148977fc802  research/lifecycle/runner.py
- third version frozen; held-out seeds 30000+, mazes

Finished 2026-12-23
- Third version tidied (imports, line length); all 19 evaluation groups gave identical numbers before and after.
059d8ff029c740c1  research/lifecycle/kernel.py
4b90ad1d127b7ed4  research/lifecycle/solvers.py
1df0b10dbe463426  research/lifecycle/adapter.py
de11e6a16d541788  research/lifecycle/runner.py
- F++: 460/460 held-out runs complete (7 event runs only after a longer drain). v0.1: 0/340.
- TLC 88/88 (results/tlc.json), lifecycle tests 30 passed, research/tla quick 17/17, existing suite 258 passed, 1 skipped.
- verify_patch: regression 1/2 before, 2/2 after; existing 254 passed either way.
- During development of version three a crash (KeyError, goal under a parked robot) was fixed before it was frozen.
Open: where the next version's scope starts, whether idle robots may be moved. See README.md.
