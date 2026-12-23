---------------------------- MODULE SharedTraffic ----------------------------
(***************************************************************************)
(* Question B: after the splice, can recovery safely share traffic with an *)
(* active non-participant?                                                 *)
(*                                                                         *)
(* One behavior step is one phase of DeterministicSimulator.tick:          *)
(*                                                                         *)
(*   complete  _complete_due_actions + _release_completed                  *)
(*   tasks     _complete_recovery_if_ready, _advance_tasks,                *)
(*             DeadlockController.refresh                                  *)
(*   admitN    _admit -> admit_normal_batch       (NORMAL_K_CRUISE)        *)
(*   admitR    _admit_recovery -> admit_recovery_group                     *)
(*                                      (RECOVERY_ADG_BOUNDED_PREFIX)      *)
(*   start     _start_actions                                              *)
(*   install   _install_recovery_if_ready, then the tick number advances   *)
(*                                                                         *)
(* Behaviors start in the quiescent, confirmed, PROPOSAL_READY snapshot of *)
(* the installation tick.  Preview is absent: DeadlockController.observe   *)
(* returns immediately while an incident is active.                        *)
(***************************************************************************)
EXTENDS Integers, Sequences, FiniteSets, SpliceContract

CONSTANTS
  Order,       \* all robot ids in Python sort order
  Participants,
  K,           \* committed horizon
  RecPath,     \* [participant -> cell sequence], solver output, tail trimmed
  RecDeps,     \* [participant -> sequence of cross-robot <<robot, index>> sets]
  Work,        \* [outsider -> sequence of [path, last]]; last = leg ends a task
  Pos0, Gen0,  \* snapshot positions and generations
  Done0, Rem0, Held0,  \* outsider progress inside its current leg
  HasPlan0,    \* does the outsider hold a plan in the snapshot?
  Inited0,     \* outsiders whose current plan already got its first K-window
  Durations,   \* [robot -> set of possible action durations]
  Release,     \* "any": an idle outsider gets its next task at any later tick
               \* "eager": the next task is always already pending
  Recurrent,   \* TRUE: Work repeats forever; the generation is then modulo 2
  LoopFrom,    \* [outsider -> leg index where a repetition starts]
  StaleEvents, \* TRUE: robustness, completions of the replaced generation arrive
               \* from outside.  The Python loop has no event queue.
  RecoveryFirst, \* design variant: evaluate recovery before normal admission
  Mut          \* research-only mutation switches

VARIABLES pos, gen, leg, has, done, rem, ledger, inited, rstate, pc
vars == <<pos, gen, leg, has, done, rem, ledger, inited, rstate, pc>>

Robots == {Order[i] : i \in 1..Len(Order)}
Outsiders == Robots \ Participants
Live == rstate \in {"INSTALLED", "EXECUTING"}
\* Once the incident is released the model stops; see Resolved.
At(phase) == pc = phase /\ rstate # "COMPLETED"
Min(a, b) == IF a < b THEN a ELSE b

\* Two labels are enough for a repeating outsider: CurrentOwner shows that no
\* claim of the previous plan survives, so a label is never reused while live.
NextGen(r) == IF Recurrent /\ r \in Outsiders /\ gen[r] # Gen0[r]
              THEN Gen0[r] ELSE gen[r] + 1

\* Python pops the plan when a task ends, so has[r] = "robot_id in world.plans".
PathOf(r) == IF r \in Participants THEN RecPath[r] ELSE Work[r][leg[r]].path
NActs(r) == Len(PathOf(r)) - 1
Unfinished(r) == has[r] /\ done[r] < NActs(r)

\* Actions are numbered from 0 as in ActionRef.action_index.
Target(r, i) == PathOf(r)[i + 2]
Source(r, i) == PathOf(r)[i + 1]
V(c) == <<"v", c>>
E(a, b) == <<"e", {a, b}>>
Claims(r, i) == IF Source(r, i) = Target(r, i) THEN {V(Source(r, i))}
                ELSE {V(Target(r, i)), E(Source(r, i), Target(r, i))}
Entries(r, i) == {<<res, r, gen[r], i>> : res \in Claims(r, i)}
CrossDeps(r, i) == IF r \in Participants /\ rstate # "READY" THEN RecDeps[r][i + 1] ELSE {}

HeldIn(L, r) == {e[4] : e \in {x \in L : x[2] = r /\ x[3] = gen[r]}}
Held(r) == HeldIn(ledger, r)
Completed(q, i) == done[q] > i

\* Everybody except r that blocks action i of r, given ledger L.
BlockersIn(L, r, i) ==
  {e[2] : e \in {x \in L : x[1] \in Claims(r, i) /\ <<x[2], x[3]>> # <<r, gen[r]>>}}
  \cup {q \in Robots \ {r} : V(pos[q]) \in Claims(r, i)}

----------------------------------------------------------------------------
Init ==
  /\ pos = Pos0 /\ gen = Gen0
  /\ leg = [r \in Outsiders |-> 1]
  /\ has = [r \in Robots |-> IF r \in Participants THEN TRUE ELSE HasPlan0[r]]
  /\ done = [r \in Robots |-> IF r \in Participants THEN 0 ELSE Done0[r]]
  /\ rem = [r \in Robots |-> IF r \in Participants THEN 0 ELSE Rem0[r]]
  /\ rstate = "READY"
  /\ ledger = UNION {UNION {{<<res, r, Gen0[r], i>> :
                 res \in LET p == Work[r][1].path IN
                         IF p[i+1] = p[i+2] THEN {V(p[i+1])}
                         ELSE {V(p[i+2]), E(p[i+1], p[i+2])}}
               : i \in Held0[r]} : r \in Outsiders}
  /\ inited = Inited0
  /\ At("install")

\* Indivisible here.  SpliceInstall justifies that at checkpoint granularity.
Install ==
  /\ pc = "install"
  /\ IF rstate = "READY"
     THEN /\ gen' = [r \in Robots |-> IF r \in Participants THEN gen[r] + 1 ELSE gen[r]]
          /\ rstate' = "INSTALLED"
     ELSE UNCHANGED <<gen, rstate>>
  /\ pc' = "complete"
  /\ UNCHANGED <<pos, leg, has, done, rem, ledger, inited>>

Complete ==
  /\ At("complete")
  /\ LET due == {r \in Robots : rem[r] = 1} IN
       /\ pos' = [r \in Robots |-> IF r \in due THEN Target(r, done[r]) ELSE pos[r]]
       /\ done' = [r \in Robots |-> IF r \in due THEN done[r] + 1 ELSE done[r]]
       /\ ledger' = ledger \ UNION {Entries(r, done[r]) : r \in due}
  /\ rem' = [r \in Robots |-> IF rem[r] > 0 THEN rem[r] - 1 ELSE 0]
  /\ pc' = "tasks"
  /\ UNCHANGED <<gen, leg, has, inited, rstate>>

RecoveryDone ==
  /\ Live
  /\ \A r \in Participants : done[r] = NActs(r) /\ rem[r] = 0 /\ Held(r) = {}

\* Leg 1 is whatever the outsider was doing in the snapshot; it never repeats.
NextLeg(o) == IF leg[o] < Len(Work[o]) THEN leg[o] + 1 ELSE LoopFrom[o]
MoreWork(o) == Recurrent \/ leg[o] < Len(Work[o])
LegDone(o) == has[o] /\ done[o] = NActs(o) /\ rem[o] = 0

\* dispatch runs before task advancement, so finishing the last leg of a task
\* leaves the robot idle (position still occupied) until the next tick, while
\* pickup -> drop-off installs the next plan inside the same phase.
Tasks ==
  /\ At("tasks")
  /\ \E given \in SUBSET {o \in Outsiders : ~has[o] /\ MoreWork(o)} :
       /\ Release = "eager" => given = {o \in Outsiders : ~has[o] /\ MoreWork(o)}
       /\ LET chained == {o \in Outsiders : LegDone(o) /\ ~Work[o][leg[o]].last}
              ended == {o \in Outsiders : LegDone(o) /\ Work[o][leg[o]].last}
              new == given \cup chained
              dropped == rstate = "STALLED" /\ "StallHeld" \notin Mut
              pdone == IF rstate = "RELEASED"
                       THEN {r \in Participants : has[r] /\ done[r] = NActs(r)
                                                  /\ rem[r] = 0} ELSE {}
          IN /\ leg' = [o \in Outsiders |-> IF o \in new THEN NextLeg(o) ELSE leg[o]]
             /\ gen' = [r \in Robots |-> IF r \in new THEN NextGen(r) ELSE gen[r]]
             /\ done' = [r \in Robots |-> IF r \in new \cup ended THEN 0 ELSE done[r]]
             /\ has' = [r \in Robots |-> CASE r \in new -> TRUE
                                          [] r \in ended \cup pdone -> FALSE
                                          [] OTHER -> has[r]]
             /\ inited' = inited \ (new \cup ended)
             /\ rstate' = IF RecoveryDone THEN "COMPLETED"
                          \* refresh compares a STALLED incident with the OLD
                          \* scope generations, so it always releases it.
                          ELSE IF dropped THEN "RELEASED" ELSE rstate
  /\ pc' = IF RecoveryFirst THEN "admitR" ELSE "admitN"
  /\ UNCHANGED <<pos, rem, ledger>>

----------------------------------------------------------------------------
(* NORMAL_K_CRUISE *)

NormalSet == {o \in Outsiders : Unfinished(o)}
             \cup (IF rstate = "RELEASED" THEN {r \in Participants : Unfinished(r)} ELSE {})

Request(r) ==
  LET held == Cardinality(Held(r))
      f == done[r] + held
  IN IF r \in inited
     THEN IF held < K /\ f < NActs(r) THEN {f} ELSE {}
     ELSE 0..(Min(K, NActs(r)) - 1)

ClearPrefix(L, r) ==   \* only used by the PartialNormal mutant
  {i \in Request(r) : \A j \in 0..i : j \in Request(r) => BlockersIn(L, r, j) = {}}

RECURSIVE NormalScan(_, _, _)
NormalScan(i, L, ini) ==
  IF i > Len(Order) THEN [L |-> L, ini |-> ini]
  ELSE LET r == Order[i] IN
       IF r \notin NormalSet THEN NormalScan(i + 1, L, ini)
       ELSE LET ok == \A a \in Request(r) : BlockersIn(L, r, a) = {}
                grant == IF ok THEN Request(r)
                         ELSE IF "PartialNormal" \in Mut THEN ClearPrefix(L, r) ELSE {}
            IN NormalScan(i + 1, L \cup UNION {Entries(r, a) : a \in grant},
                          IF ok \/ grant # {} THEN ini \cup {r} ELSE ini)

AdmitNormal ==
  /\ At("admitN")
  /\ LET s == NormalScan(1, ledger, inited) IN ledger' = s.L /\ inited' = s.ini
  /\ pc' = IF RecoveryFirst THEN "start" ELSE "admitR"
  /\ UNCHANGED <<pos, gen, leg, has, done, rem, rstate>>

----------------------------------------------------------------------------
(* RECOVERY_ADG_BOUNDED_PREFIX: K layers over participants in id order *)

PSeq == SelectSeq(Order, LAMBDA r : r \in Participants)

DepOK(r, i, L) ==
  CASE "NoCrossDep" \in Mut -> TRUE
    [] "GrantedDep" \in Mut ->   \* a merely granted predecessor is accepted
         \A d \in CrossDeps(r, i) : Completed(d[1], d[2]) \/ d[2] \in HeldIn(L, d[1])
    [] OTHER -> \A d \in CrossDeps(r, i) : Completed(d[1], d[2])

\* BypassLedger / BypassOccupancy model a recovery-private authority that
\* forgets about non-participants.
RecBlockers(L, r, i) ==
  LET byClaim == {e[2] : e \in {x \in L : x[1] \in Claims(r, i)
                                          /\ <<x[2], x[3]>> # <<r, gen[r]>>}}
      byBody == {q \in Robots \ {r} : V(pos[q]) \in Claims(r, i)}
  IN (IF "BypassLedger" \in Mut THEN byClaim \cap Participants ELSE byClaim)
     \cup (IF "BypassOccupancy" \in Mut THEN byBody \cap Participants ELSE byBody)

RECURSIVE RecScan(_, _)
RecScan(n, s) ==
  IF n = K * Len(PSeq) THEN s
  ELSE LET r == PSeq[(n % Len(PSeq)) + 1]
           i == done[r] + Cardinality(HeldIn(s.L, r))
       IN IF r \in s.blocked \/ Cardinality(HeldIn(s.L, r)) >= K THEN RecScan(n + 1, s)
          ELSE IF i >= NActs(r)
          THEN RecScan(n + 1, [s EXCEPT !.blocked = @ \cup {r}])
          ELSE IF ~DepOK(r, i, s.L)
          THEN RecScan(n + 1, [s EXCEPT !.blocked = @ \cup {r}])
          ELSE LET b == RecBlockers(s.L, r, i) IN
               IF b # {}
               THEN RecScan(n + 1, [s EXCEPT !.blocked = @ \cup {r},
                                             !.ext = @ \/ (b \cap Outsiders # {})])
               ELSE RecScan(n + 1, [s EXCEPT !.L = @ \cup Entries(r, i)])

AdmitRecovery ==
  /\ At("admitR")
  /\ IF Live
     THEN LET s == RecScan(0, [L |-> ledger, blocked |-> {}, ext |-> FALSE])
              idle == \A r \in Participants : rem[r] = 0
              noClaims == \A r \in Participants : HeldIn(s.L, r) = {}
              unfinished == \E r \in Participants : Unfinished(r)
          IN /\ ledger' = s.L
             /\ rstate' = IF /\ unfinished /\ s.L = ledger
                             /\ (idle \/ "StallIgnoresRunning" \in Mut)
                             /\ (noClaims \/ "StallIgnoresRunning" \in Mut)
                             /\ (~s.ext \/ "ExternalStalls" \in Mut)
                          THEN "STALLED" ELSE rstate
             \* Python marks every granted recovery plan as initialised.
             /\ inited' = inited \cup {r \in Participants : HeldIn(s.L, r) # Held(r)}
     ELSE UNCHANGED <<ledger, rstate, inited>>
  /\ pc' = IF RecoveryFirst THEN "admitN" ELSE "start"
  /\ UNCHANGED <<pos, gen, leg, has, done, rem>>

----------------------------------------------------------------------------
(* The unified executor *)

Eligible(r) ==
  /\ Unfinished(r) /\ rem[r] = 0 /\ done[r] \in Held(r)
  /\ \/ "StartIgnoresDeps" \in Mut
     \/ \A d \in CrossDeps(r, done[r]) : Completed(d[1], d[2])

Start ==
  /\ At("start")
  /\ LET go == {r \in Robots : Eligible(r)} IN
       /\ \E dur \in [go -> UNION {Durations[r] : r \in Robots}] :
            /\ \A r \in go : dur[r] \in Durations[r]
            /\ rem' = [r \in Robots |-> IF r \in go THEN dur[r] ELSE rem[r]]
       /\ rstate' = IF rstate = "INSTALLED" /\ go \cap Participants # {}
                    THEN "EXECUTING" ELSE rstate
       /\ ledger' = IF "ReleaseAtStart" \in Mut
                    THEN ledger \ UNION {Entries(r, done[r]) : r \in go} ELSE ledger
  /\ pc' = "install"
  /\ UNCHANGED <<pos, gen, leg, has, done, inited>>

\* Python rejects a stale ActionRef in WorldState.action, Robot.owns_current_version
\* and CommittedReservationLedger.release_completed.
StaleCompletion ==
  /\ StaleEvents /\ Live
  /\ \E r \in Participants, i \in 0..2 :
       LET g == Gen0[r]
           accepted == (g = gen[r] \/ "NoGenCheck" \in Mut) /\ rem[r] > 0 /\ i = done[r]
       IN /\ accepted
          /\ pos' = [pos EXCEPT ![r] = Target(r, i)]
          /\ done' = [done EXCEPT ![r] = i + 1]
          /\ rem' = [rem EXCEPT ![r] = 0]
          /\ ledger' = ledger \ Entries(r, i)
  /\ UNCHANGED <<gen, leg, has, inited, rstate, pc>>

\* The incident is released; what happens afterwards is outside this model.
Resolved == rstate = "COMPLETED" /\ UNCHANGED vars

Next == \/ Install \/ Complete \/ Tasks \/ AdmitNormal \/ AdmitRecovery \/ Start
        \/ StaleCompletion \/ Resolved
Spec == Init /\ [][Next]_vars
FairSpec == Spec /\ WF_vars(Next)      \* only: the tick loop keeps running

============================================================================
