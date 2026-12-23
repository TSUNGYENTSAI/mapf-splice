---------------------------- MODULE SpliceInstall ----------------------------
(***************************************************************************)
(* Question A: can an obsolete or partial proposal become visible?         *)
(*                                                                         *)
(* Python anchors (src/mapf_splice):                                       *)
(*   Confirm / Plan   simulation._confirm, _attempt_recovery               *)
(*   Check            recovery.commit_recovery_splice, guards in order     *)
(*   StageOne         world.replace_plan_group, the replacement loop       *)
(*   SwapRobots/Plans world.replace_plan_group, last statement             *)
(*   Record           deadlock.DeadlockController.record_install_success   *)
(*   Refresh          deadlock.DeadlockController.refresh                  *)
(*                                                                         *)
(* pc = "idle" is a point where the simulator can take a FrameRecorder     *)
(* checkpoint.  obs is what such an observer last saw; it lags during the  *)
(* micro-steps, so atomic visibility is checked, not defined.              *)
(***************************************************************************)
EXTENDS Integers, Sequences, FiniteSets, SpliceContract

CONSTANTS
  ScopeSeq,       \* participants in robot-id order, e.g. <<"R1","R2","R3">>
  Outsiders,      \* e.g. {"R4"}
  Cores,          \* possible trigger cores, each a subset of the scope
  Kinds,          \* solver outcomes: "good", "badDep", "badLast", "fail"
  MaxIncidents,
  MaxVer,         \* participant generation bound
  MaxOutVer,      \* outsider generation bound
  Late,           \* FALSE: confirm, plan, install happen in one tick (Python)
                  \* TRUE : robustness, proposals may arrive later, any order
  Faults,         \* injected participant changes: "replan","phase","nudge","resume"
  MaxFaults,      \* at most this many injected faults per behavior
  ObserveInside,  \* TRUE: robustness, an observer may run between micro-steps
  Mut             \* research-only mutation switches

VARIABLES
  robots,   \* [id -> [pos, ver, task, phase, busy]]
  plans,    \* [id -> [ver, task, body]]
  ledger,   \* set of <<id, ver>> that own committed actions
  ctl,      \* active incident record or NoInc
  props,    \* every proposal ever produced (object identity = id)
  n,        \* incidents confirmed so far, also the confirmation tick identity
  nf,       \* faults injected so far
  pc, call, \* installation micro-state
  obs       \* last checkpoint: [w, ledger, ctl, ev]

vars == <<robots, plans, ledger, ctl, props, n, nf, pc, call, obs>>

Scope == {ScopeSeq[i] : i \in 1..Len(ScopeSeq)}
Robots == Scope \cup Outsiders
NoInc == [rstate |-> "NONE"]
NoCall == [id |-> 0]
Active == ctl # NoInc
NoEv == [type |-> "none", id |-> 0, why |-> ""]

World(rb, pl) ==
  [r \in Robots |-> [pos |-> rb[r].pos, ver |-> rb[r].ver, planVer |-> pl[r].ver,
                     task |-> rb[r].task, phase |-> rb[r].phase, body |-> pl[r].body]]

See(ev) == obs' = [w |-> World(robots', plans'), ledger |-> ledger', ctl |-> ctl', ev |-> ev]
Peek == IF ObserveInside
        THEN See([type |-> "inside", id |-> call.id, why |-> ""])
        ELSE UNCHANGED obs

Init ==
  /\ robots = [r \in Robots |-> [pos |-> 0, ver |-> 2, task |-> "T", phase |-> 0,
                                 busy |-> r \in Outsiders]]
  /\ plans = [r \in Robots |-> [ver |-> 2, task |-> "T", body |-> "astar"]]
  /\ ledger = {<<r, 2>> : r \in Outsiders}
  /\ ctl = NoInc /\ props = {} /\ n = 0 /\ nf = 0
  /\ pc = "idle" /\ call = NoCall
  /\ obs = [w |-> World(robots, plans), ledger |-> ledger, ctl |-> ctl, ev |-> NoEv]

----------------------------------------------------------------------------
(* Controller steps outside the installation call *)

Confirm ==
  /\ pc = "idle" /\ ~Active /\ n < MaxIncidents
  /\ \A r \in Scope : ~robots[r].busy /\ <<r, robots[r].ver>> \notin ledger
  /\ \E core \in Cores :
       ctl' = [core |-> core, scope |-> [r \in Scope |-> robots[r].ver],
               ctick |-> n + 1, rstate |-> "NOT_ATTEMPTED", prop |-> 0,
               inst |-> [r \in Scope |-> 0]]
  /\ n' = n + 1
  /\ UNCHANGED <<robots, plans, ledger, props, nf, pc, call>>
  /\ See([type |-> "confirm", id |-> n + 1, why |-> ""])

\* Solver outcome.  "fail" is a typed planning failure.  "badDep" and
\* "badLast" cannot be built by RecoveryProposal.__post_init__; they stand for
\* a proposal corrupted after construction (direct API probe).
Plan ==
  /\ pc = "idle" /\ Active /\ ctl.rstate = "NOT_ATTEMPTED"
  /\ \E k \in Kinds :
       IF k = "fail"
       THEN /\ ctl' = [ctl EXCEPT !.rstate = "PLAN_FAILED"]
            /\ UNCHANGED props
            /\ UNCHANGED <<robots, plans, ledger, n, nf, pc, call>>
            /\ See([type |-> "plan-failed", id |-> ctl.ctick, why |-> ""])
       ELSE /\ props' = props \cup
                 {[id |-> ctl.ctick, core |-> ctl.core, scope |-> ctl.scope,
                   ctick |-> ctl.ctick, kind |-> k,
                   start |-> [r \in Scope |-> robots[r].pos],
                   phase |-> [r \in Scope |-> robots[r].phase]]}
            /\ ctl' = [ctl EXCEPT !.rstate = "PROPOSAL_READY", !.prop = ctl.ctick]
            /\ UNCHANGED <<robots, plans, ledger, n, nf, pc, call>>
            /\ See([type |-> "proposal", id |-> ctl.ctick, why |-> ""])

\* In the current runtime nothing else can run between confirm and install.
InPipeline == Active /\ ctl.rstate \in {"NOT_ATTEMPTED", "PROPOSAL_READY"}
EnvMayRun == pc = "idle" /\ (Late \/ ~InPipeline)

Refresh ==
  /\ EnvMayRun /\ Active
  /\ LET want == IF ctl.rstate = "INSTALLED" THEN ctl.inst ELSE ctl.scope
     IN \E r \in Scope : robots[r].ver # want[r] \/ plans[r].ver # want[r]
  /\ ctl' = NoInc
  /\ UNCHANGED <<robots, plans, ledger, props, n, nf, pc, call>>
  /\ See([type |-> "invalidated", id |-> 0, why |-> ""])

\* R4 may move, finish, release and re-plan at any time.
OutsiderStep ==
  /\ EnvMayRun
  /\ \E r \in Outsiders :
       \/ /\ robots' = [robots EXCEPT ![r].pos = 1 - @]
          /\ UNCHANGED <<plans, ledger>>
       \/ /\ robots[r].ver < MaxOutVer
          /\ robots' = [robots EXCEPT ![r].ver = @ + 1]
          /\ plans' = [plans EXCEPT ![r].ver = @ + 1]
          /\ ledger' = (ledger \ {<<r, robots[r].ver>>}) \cup {<<r, robots[r].ver + 1>>}
  /\ UNCHANGED <<ctl, props, n, nf, pc, call>>
  /\ See([type |-> "outsider", id |-> 0, why |-> ""])

\* Recovery finished and tasks re-planned: a new generation, a later incident.
NextTask ==
  /\ EnvMayRun /\ Active /\ ctl.rstate = "INSTALLED"
  /\ \A r \in Scope : robots[r].ver < MaxVer
  /\ robots' = [r \in Robots |-> IF r \in Scope THEN [robots[r] EXCEPT !.ver = @ + 1] ELSE robots[r]]
  /\ plans' = [r \in Robots |-> IF r \in Scope
                 THEN [plans[r] EXCEPT !.ver = @ + 1, !.body = "astar"] ELSE plans[r]]
  /\ ctl' = NoInc
  /\ UNCHANGED <<ledger, props, n, nf, pc, call>>
  /\ See([type |-> "next-task", id |-> 0, why |-> ""])

\* Injected faults.  Containment prevents all of these in the current runtime.
Fault ==
  /\ EnvMayRun /\ Active /\ ctl.rstate = "PROPOSAL_READY" /\ nf < MaxFaults
  /\ \E r \in Scope :
       \/ /\ "replan" \in Faults /\ robots[r].ver < MaxVer /\ ~robots[r].busy
          /\ robots' = [robots EXCEPT ![r].ver = @ + 1]
          /\ plans' = [plans EXCEPT ![r].ver = @ + 1]
          /\ UNCHANGED ledger
       \/ /\ "phase" \in Faults
          /\ robots' = [robots EXCEPT ![r].phase = 1 - @]
          /\ UNCHANGED <<plans, ledger>>
       \/ /\ "nudge" \in Faults
          /\ robots' = [robots EXCEPT ![r].pos = 1 - @]
          /\ UNCHANGED <<plans, ledger>>
       \/ /\ "resume" \in Faults /\ ~robots[r].busy
          /\ robots' = [robots EXCEPT ![r].busy = TRUE]
          /\ ledger' = ledger \cup {<<r, robots[r].ver>>}
          /\ UNCHANGED plans
  /\ nf' = nf + 1
  /\ UNCHANGED <<ctl, props, n, pc, call>>
  /\ See([type |-> "fault", id |-> 0, why |-> ""])

----------------------------------------------------------------------------
(* commit_recovery_splice *)

BeginInstall ==
  /\ pc = "idle"
  /\ \E p \in props :
       /\ Late \/ (Active /\ ctl.rstate = "PROPOSAL_READY" /\ p.id = ctl.prop)
       /\ call' = [id |-> p.id, p |-> p, i |-> 1, sr |-> robots, sp |-> plans]
  /\ pc' = "check"
  /\ UNCHANGED <<robots, plans, ledger, ctl, props, n, nf, obs>>

On(g) == g \notin Mut

\* The same guard order as Python; "" means every guard passed.
Reason(p) ==
  IF ~Active THEN "no-active-incident"
  ELSE IF ctl.rstate # "PROPOSAL_READY" THEN "proposal-not-ready"
  ELSE IF On("NoIdentity") /\ p.id # ctl.prop THEN "incident-mismatch"
  ELSE IF On("NoIncidentRef") /\ (p.core # ctl.core \/ p.scope # ctl.scope)
       THEN "scope-mismatch"
  ELSE IF On("NoIncidentRef") /\ p.ctick # ctl.ctick THEN "stale-confirmation"
  ELSE IF On("NoVersion") /\ \E r \in Scope : robots[r].ver # ctl.scope[r]
                                              \/ plans[r].ver # ctl.scope[r]
                                              \/ p.scope[r] # ctl.scope[r]
       THEN "stale-plan-version"
  ELSE IF On("NoPosition") /\ \E r \in Scope : robots[r].pos # p.start[r]
       THEN "stale-position"
  ELSE IF On("NoQuiescence") /\ \E r \in Scope : robots[r].busy THEN "not-quiescent"
  ELSE IF On("NoQuiescence") /\ \E r \in Scope : <<r, robots[r].ver>> \in ledger
       THEN "reservation-state-mismatch"
  ELSE IF On("NoPhase") /\ \E r \in Scope : robots[r].phase # p.phase[r]
       THEN "task-or-phase-changed"
  ELSE IF On("NoReplacementCheck") /\ \E r \in Scope : p.scope[r] # ctl.scope[r]
                                                       \/ p.start[r] # robots[r].pos
       THEN "invalid-replacement-plan"
  ELSE IF On("NoDependency") /\ p.kind = "badDep" THEN "invalid-dependency-graph"
  ELSE IF p.kind = "badLast" THEN "invalid-replacement-plan"
  ELSE ""

\* With NoPrecheck the validation happens per robot while publishing.
RobotReason(p, r) ==
  IF robots[r].ver # p.scope[r] \/ robots[r].pos # p.start[r]
     \/ robots[r].phase # p.phase[r] \/ robots[r].busy
     \/ (p.kind = "badLast" /\ r = ScopeSeq[Len(ScopeSeq)])
  THEN "invalid-replacement-plan" ELSE ""

Fail(why) ==
  /\ pc' = "idle" /\ call' = NoCall
  /\ ctl' = IF Active /\ ctl.rstate = "PROPOSAL_READY" /\ call.id = ctl.prop
            THEN [ctl EXCEPT !.rstate = "INSTALL_FAILED"] ELSE ctl
  /\ See([type |-> "install-fail", id |-> call.id, why |-> why])

\* Second layer: replace_plan_group re-checks every robot while it builds the
\* staged copy.  It does not look at the task phase.
StagedReason(p, r) ==
  IF On("NoReplacementCheck") /\ (robots[r].ver # p.scope[r] \/ robots[r].pos # p.start[r]
                                  \/ robots[r].busy \/ <<r, robots[r].ver>> \in ledger)
  THEN "invalid-replacement-plan" ELSE ""

PerRobotReasons ==
  {"stale-plan-version", "stale-position", "not-quiescent",
   "reservation-state-mismatch", "task-or-phase-changed", "invalid-replacement-plan"}

Check ==
  /\ pc = "check"
  /\ UNCHANGED <<robots, plans, ledger, props, n, nf>>
  /\ LET why == Reason(call.p) IN
       IF why = "" \/ ("NoPrecheck" \in Mut /\ why \in PerRobotReasons)
       THEN pc' = "stage" /\ UNCHANGED <<call, ctl>> /\ Peek
       ELSE Fail(why)

NewRobot(r) == [robots[r] EXCEPT !.ver = call.p.scope[r] + 1]
NewPlan(r) == [plans[r] EXCEPT !.ver = call.p.scope[r] + 1, !.body = "adg"]
InPlace == "InPlace" \in Mut \/ "NoPrecheck" \in Mut

StageOne ==
  /\ pc = "stage"
  /\ UNCHANGED <<ledger, props, n, nf>>
  /\ LET r == ScopeSeq[call.i]
         why == IF "NoPrecheck" \in Mut THEN RobotReason(call.p, r)
                ELSE StagedReason(call.p, r)
     IN IF why # ""
        THEN UNCHANGED <<robots, plans>> /\ Fail(why)
        ELSE /\ IF InPlace
                THEN /\ robots' = [robots EXCEPT ![r] = NewRobot(r)]
                     /\ plans' = [plans EXCEPT ![r] = NewPlan(r)]
                     /\ call' = [call EXCEPT !.i = @ + 1]
                ELSE /\ call' = [call EXCEPT !.i = @ + 1, !.sr[r] = NewRobot(r),
                                             !.sp[r] = NewPlan(r)]
                     /\ UNCHANGED <<robots, plans>>
             /\ pc' = IF call.i < Len(ScopeSeq) THEN "stage"
                      ELSE IF InPlace THEN "record" ELSE "swapRobots"
             /\ UNCHANGED ctl /\ Peek

\* self.robots, self.plans = staged.robots, staged.plans  (two stores)
SwapRobots ==
  /\ pc = "swapRobots" /\ robots' = call.sr /\ pc' = "swapPlans"
  /\ UNCHANGED <<plans, ledger, ctl, props, n, nf, call>> /\ Peek
SwapPlans ==
  /\ pc = "swapPlans" /\ plans' = call.sp /\ pc' = "record"
  /\ UNCHANGED <<robots, ledger, ctl, props, n, nf, call>> /\ Peek

\* record_install_success raises DomainError unless its preconditions hold.
RecordOK ==
  /\ Active /\ ctl.rstate = "PROPOSAL_READY"
  /\ \A r \in Scope : call.p.scope[r] + 1 = ctl.scope[r] + 1
Record ==
  /\ pc = "record" /\ UNCHANGED <<robots, plans, ledger, props, n, nf>>
  /\ IF RecordOK
     THEN /\ ctl' = [ctl EXCEPT !.rstate = "INSTALLED",
                       !.inst = [r \in Scope |-> ctl.scope[r] + 1]]
          /\ pc' = "idle" /\ call' = NoCall
          /\ See([type |-> "install-ok", id |-> call.id, why |-> ""])
     ELSE /\ pc' = "raised" /\ UNCHANGED <<ctl, call>>
          /\ See([type |-> "raised", id |-> call.id, why |-> "record"])

\* Explicit terminal self-loop: the bounded incident budget is exhausted.
Finished ==
  /\ pc = "idle" /\ n = MaxIncidents /\ ~InPipeline
  /\ UNCHANGED vars

Next == \/ Confirm \/ Plan \/ Refresh \/ OutsiderStep \/ NextTask \/ Fault
        \/ BeginInstall \/ Check \/ StageOne \/ SwapRobots \/ SwapPlans \/ Record
        \/ Finished
Spec == Init /\ [][Next]_vars

----------------------------------------------------------------------------
(* Properties, all stated over obs, never over the staging variables *)

TypeOK ==
  /\ DOMAIN robots = Robots /\ DOMAIN plans = Robots
  /\ \A r \in Robots : robots[r].ver \in 2..(MaxVer + 1) /\ robots[r].pos \in 0..1
  /\ pc \in {"idle","check","stage","swapRobots","swapPlans","record","raised"}
  /\ n \in 0..MaxIncidents /\ nf \in 0..MaxFaults /\ \A p \in props : p.id \in 1..MaxIncidents

ObsConsistent == WorldConsistent(obs.w)

\* No checkpoint shows some, but not all, participants on the new generation.
AllOrNothing ==
  LET adg == {r \in Scope : obs.w[r].body = "adg"} IN adg = {} \/ adg = Scope

\* World and controller agree whenever a checkpoint is taken.
BookkeepingAgrees ==
  /\ obs.ev.type # "raised"
  /\ (obs.ctl # NoInc /\ obs.ctl.rstate = "INSTALLED")
       => \A r \in Scope : obs.w[r].ver = obs.ctl.inst[r]
  /\ (\A r \in Scope : obs.w[r].body = "adg")
       => obs.ctl # NoInc /\ obs.ctl.rstate = "INSTALLED"

Became(t) == obs'.ev # obs.ev /\ obs'.ev.type = t

SuccessContract ==
  [][Became("install-ok") => SpliceApplied(obs.w, obs'.w, Scope)
                             /\ obs'.ledger = obs.ledger]_vars

RejectionContract ==
  [][Became("install-fail") => obs'.w = obs.w /\ obs'.ledger = obs.ledger]_vars

\* Truth is taken from the world, not from the guards: what the proposal was
\* computed from must still hold for every participant at publication time.
PublishedFactsFresh ==
  [][Became("install-ok") =>
       \E p \in props : /\ p.id = obs'.ev.id
                        /\ \A r \in Scope : /\ obs.w[r].ver = p.scope[r]
                                            /\ obs.w[r].pos = p.start[r]
                                            /\ obs.w[r].phase = p.phase[r]
                                            /\ <<r, p.scope[r]>> \notin obs.ledger
                        /\ p.kind = "good"]_vars

\* Identity: only the proposal recorded by the active incident is published.
PublishedIdentityCurrent ==
  [][Became("install-ok") => obs.ctl # NoInc /\ obs'.ev.id = obs.ctl.prop]_vars

----------------------------------------------------------------------------
(* Reachability probes: each is EXPECTED to be violated by a witness *)
ProbeInstalled == obs.ev.type # "install-ok"
ProbeCoreSmaller == ~(obs.ev.type = "install-ok" /\ obs.ctl.core # Scope)
ProbeSecondIncident == ~(obs.ev.type = "install-ok" /\ obs.ev.id = 2)
ProbePlanFailed == obs.ev.type # "plan-failed"
ProbeRejected == obs.ev.type # "install-fail"
ProbeStaleOld == ~(obs.ev.type = "install-fail" /\ obs.ev.why = "incident-mismatch")
ProbeStaleVersion == obs.ev.why # "stale-plan-version"
ProbeStalePosition == obs.ev.why # "stale-position"
ProbePhaseChanged == obs.ev.why # "task-or-phase-changed"
ProbeNotQuiescent == obs.ev.why # "not-quiescent"
ProbeBadDependency == obs.ev.why # "invalid-dependency-graph"
=============================================================================
