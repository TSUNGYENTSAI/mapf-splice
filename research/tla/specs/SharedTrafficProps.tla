------------------------- MODULE SharedTrafficProps -------------------------
(* Properties of SharedTraffic.  None of them is used as a guard. *)
EXTENDS SharedTraffic

TypeOK ==
  /\ pc \in {"install", "complete", "tasks", "admitN", "admitR", "start"}
  /\ rstate \in {"READY", "INSTALLED", "EXECUTING", "COMPLETED", "STALLED", "RELEASED"}
  /\ \A r \in Robots : /\ rem[r] >= 0 /\ (rem[r] > 0 => has[r])
                       /\ has[r] => done[r] \in 0..NActs(r)
  /\ inited \subseteq Robots

Running == {r \in Robots : rem[r] > 0}

VertexExclusion == \A r, q \in Robots : r # q => pos[r] # pos[q]

\* Motion obligations come from rem/done/pos, independent of the ledger.
MotionExclusion ==
  \A r \in Running : \A q \in Robots \ {r} :
    /\ Target(r, done[r]) # pos[q]
    /\ q \in Running =>
         /\ Target(r, done[r]) # Target(q, done[q])
         /\ Source(r, done[r]) # Target(r, done[r]) =>
              {Source(r, done[r]), Target(r, done[r])}
                # {Source(q, done[q]), Target(q, done[q])}

\* The ledger is a relation, so a double grant would stay visible.
SingleOwner == \A x, y \in ledger : x[1] = y[1] => <<x[2], x[3]>> = <<y[2], y[3]>>
CurrentOwner == \A x \in ledger : has[x[2]] /\ x[3] = gen[x[2]]
RunningCovered == \A r \in Running : Entries(r, done[r]) \subseteq ledger
RunningDepsDone ==
  \A r \in Running : \A d \in CrossDeps(r, done[r]) : Completed(d[1], d[2])
BoundedPrefix ==
  \A r \in Robots : has[r] => /\ Cardinality(Held(r)) <= K
                             /\ Held(r) = done[r]..(done[r] + Cardinality(Held(r)) - 1)

\* Every newly published entry was free with respect to everybody else.
GrantsWereFree ==
  [][\A x \in ledger' \ ledger :
       /\ \A y \in ledger : y[1] = x[1] => y[2] = x[2]
       /\ \A q \in Robots \ {x[2]} : x[1] # V(pos[q])]_vars

\* An action ends only in the completion phase, after its full duration.
CompletionOnTime ==
  [][\A r \in Robots : pos'[r] # pos[r] => pc = "complete" /\ rem[r] = 1]_vars

\* NORMAL_K_CRUISE: the first grant of a plan is the whole K-window or nothing.
InitialWindowAtomic ==
  [][pc = "admitN" => \A r \in Outsiders \ inited :
       Unfinished(r) => LET h == {e[4] : e \in {x \in ledger' : x[2] = r}}
                        IN h = {} \/ h = 0..(Min(K, NActs(r)) - 1)]_vars

View == [r \in Robots |-> [pos |-> pos[r], ver |-> gen[r], planVer |-> gen[r],
          task |-> IF r \in Outsiders THEN leg[r] ELSE 0,
          phase |-> IF r \in Outsiders THEN done[r] ELSE 0,
          body |-> IF r \in Participants /\ rstate = "READY" THEN "old" ELSE "cur"]]
InstallStep == rstate = "READY" /\ rstate' = "INSTALLED"
InstallMeetsContract ==
  [][InstallStep => /\ SpliceApplied(View, View', Participants)
                    /\ ledger' = ledger /\ rem' = rem /\ pc = "install"]_vars

\* Independent statement of the documented terminal criterion.
FrontierOf(r) == done[r] + Cardinality(Held(r))
StallOnlyWhenInternal ==
  [][(rstate # "STALLED" /\ rstate' = "STALLED") =>
       /\ \A r \in Participants : rem[r] = 0 /\ Held(r) = {}
       /\ \A r \in Participants : Unfinished(r) =>
            \/ \E d \in CrossDeps(r, done[r]) : ~Completed(d[1], d[2])
            \/ BlockersIn(ledger, r, done[r]) \subseteq Participants]_vars

StallUnreachable == rstate # "STALLED"
StallIsTerminal == [][rstate = "STALLED" => rstate' = "STALLED"]_vars

----------------------------------------------------------------------------
(* Permanent circular wait.  Need(r) is who blocks what r must acquire next. *)
MustAcquire(r) ==
  IF (r \in Participants /\ Live) \/ r \in inited THEN {FrontierOf(r)} ELSE Request(r)
Need(r) ==
  (UNION {BlockersIn(ledger, r, i) : i \in {j \in MustAcquire(r) : j < NActs(r)}})
  \cup {d[1] : d \in {x \in CrossDeps(r, done[r]) : ~Completed(x[1], x[2])}}
\* Before the splice the participants still follow their old plans.
Idle(r) == rstate # "READY" /\ Unfinished(r) /\ rem[r] = 0 /\ Held(r) = {}
RECURSIVE Shrink(_)
Shrink(S) == LET T == {r \in S : Need(r) \cap S # {}} IN IF T = S THEN S ELSE Shrink(T)
\* Greatest set of motionless, unauthorised robots each blocked inside the set.
DeadSet == Shrink({r \in Robots : Idle(r)})
MixedDead == Live /\ DeadSet \cap Participants # {} /\ DeadSet \cap Outsiders # {}

NoMixedDeadlock == ~MixedDead
\* No false positive: once in such a set, always in it.
DeadIsForever == [][DeadSet \subseteq DeadSet']_vars

----------------------------------------------------------------------------
(* Temporal, under FairSpec *)
EventuallyCompleted == <>(rstate = "COMPLETED")
\* No false negative: a recovery that never completes is in a circular wait.
CompletedOrDetected == <>(rstate = "COMPLETED" \/ MixedDead)

----------------------------------------------------------------------------
(* Reachability probes, EXPECTED to be violated *)
ProbeCompleted == rstate # "COMPLETED"
ProbeExternalWait ==   \* recovery frontier blocked by a non-participant
  ~(pc = "start" /\ Live /\ \E r \in Participants :
      Unfinished(r) /\ FrontierOf(r) < NActs(r)
      /\ BlockersIn(ledger, r, FrontierOf(r)) \cap Outsiders # {})
ProbeOutsiderMovesDuringRecovery ==
  ~(rstate = "EXECUTING" /\ \E o \in Outsiders : rem[o] > 0)
ProbeOutsiderReplansDuringRecovery ==
  ~(rstate = "EXECUTING" /\ \E o \in Outsiders : gen[o] > Gen0[o])
ProbeBothRejected ==   \* two claims compete: each wants what the other holds
  ~(pc = "start" /\ Live /\ \E r \in Participants, o \in Outsiders :
      /\ Unfinished(r) /\ Unfinished(o) /\ rem[r] > 0 /\ rem[o] > 0
      /\ FrontierOf(r) < NActs(r) /\ FrontierOf(o) < NActs(o)
      /\ o \in BlockersIn(ledger, r, FrontierOf(r))
      /\ r \in BlockersIn(ledger, o, FrontierOf(o)))
ProbeFullPrefix ==
  ~\E r \in Participants : rstate # "READY" /\ Cardinality(Held(r)) = K
ProbeStalled == rstate # "STALLED"
\* Violated by a run that waits for a non-participant and still completes.
WaitsForOutsider ==
  pc = "start" /\ Live /\ \E r \in Participants :
    /\ Unfinished(r) /\ rem[r] = 0 /\ Held(r) = {}
    /\ \A d \in CrossDeps(r, done[r]) : Completed(d[1], d[2])
    /\ BlockersIn(ledger, r, done[r]) \cap Outsiders # {}
ProbeRetryNeverCompletes == [](WaitsForOutsider => [](rstate # "COMPLETED"))
=============================================================================
