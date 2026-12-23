------------------------------ MODULE Lifecycle ------------------------------
(***************************************************************************)
(* When may a recovery incident end, and what may happen next?             *)
(*                                                                         *)
(* One step is one whole tick of LifecycleSimulator.  The phases keep the  *)
(* order of the Python code; each is a function on a record, so collapsing *)
(* them hides no choice.  The only choices are action durations, release   *)
(* of the next leg, and (AnyScope) what the detector opens.                *)
(*                                                                         *)
(* A plan is what is left of it: path[r][1] is the position of r.  Action  *)
(* e of q means "the action after which q has e-1 actions left"; numbers   *)
(* counted from the end do not shift while q drives.  Generations are not  *)
(* needed: replacing a plan somebody still depends on sets `orphan`.       *)
(*                                                                         *)
(* Route and Oracle are computed by the real find_path and plan_group.     *)
(* TLCEval only forces evaluation; without it TLC keeps the functions as   *)
(* closures and recomputes all earlier phases in every later one.         *)
(***************************************************************************)
EXTENDS Integers, Sequences, FiniteSets, TLC

CONSTANTS
  Order,      \* robot ids in Python sort order
  K,          \* committed horizon
  Start,      \* [robot -> cell]
  Legs,       \* [robot -> sequence of goals]
  Loop,       \* robots that repeat their legs for ever
  Eager,      \* TRUE: the next leg starts at once; FALSE: at any later tick
  Route,      \* [<<from, to>> -> cells]
  Oracle,     \* [{<<robot, position, goal>>} -> [path, deps, waits]]
  Durations,  \* possible durations of one action
  Handoff,    \* "goals" (v0.1) | "deps" | "install"
  Yield,      \* TRUE: an idle robot steps aside for whoever waits for it
  AnyScope,   \* TRUE: any obligation-closed group may be contained at any time
  Mut

VARIABLES s, orphan, miss
vars == <<s, orphan, miss>>

Robots == {Order[i] : i \in 1..Len(Order)}
Min(a, b) == IF a < b THEN a ELSE b
None == [st |-> "none", scope |-> {}]
Free == ""       \* staged[r]: not staged, or the keeper is done
N(t, r) == Len(t.path[r]) - 1
Pos(t, r) == t.path[r][1]
Goal(t, r) == t.goal[r]
V(c) == <<"v", c>>
E(a, b) == <<"e", {a, b}>>
Claims(t, r, i) ==
  LET a == t.path[r][i]  b == t.path[r][i + 1]
  IN IF a = b THEN {V(a)} ELSE {V(b), E(a, b)}
Held(t, r) == UNION {Claims(t, r, i) : i \in 1..t.h[r]}
Bound(t, r) == \E i \in 1..N(t, r) : t.deps[r][i] # {}
Obligations(t) ==
  UNION {{<<r, d[1]>> : d \in UNION {t.deps[r][i] : i \in 1..N(t, r)}} : r \in Robots}
Contained(t, r) == t.inc.st = "drain" /\ r \in t.inc.scope
InLive(t, r) == t.inc.st = "live" /\ r \in t.inc.scope
Blockers(t, r, i) ==
  {q \in Robots \ {r} : Claims(t, r, i) \cap (Held(t, q) \cup {V(Pos(t, q))}) # {}}
NoDeps(p) == TLCEval([i \in 1..(Len(p) - 1) |-> {}])

Init ==
  /\ s = [path |-> [r \in Robots |-> <<Start[r]>>],
          deps |-> [r \in Robots |-> <<>>],
          h |-> [r \in Robots |-> 0], rem |-> [r \in Robots |-> 0],
          init |-> [r \in Robots |-> FALSE],
          leg |-> [r \in Robots |-> 0],  \* 0 = not started, Len + 1 = idle for good
          goal |-> Start,
          staged |-> [r \in Robots |-> Free], inc |-> None]
  /\ orphan = FALSE /\ miss = {}

----------------------------------------------------------------------------
(* Completions, discharge of met obligations, end of a live incident *)
Complete(t) ==
  LET due == {r \in Robots : t.rem[r] = 1}
  IN [t EXCEPT
       !.path = TLCEval([r \in Robots |-> IF r \in due THEN Tail(@[r]) ELSE @[r]]),
       !.deps = TLCEval([r \in Robots |-> IF r \in due THEN Tail(@[r]) ELSE @[r]]),
       !.h = TLCEval([r \in Robots |-> IF r \in due THEN @[r] - 1 ELSE @[r]]),
       !.rem = TLCEval([r \in Robots |-> IF @[r] > 0 THEN @[r] - 1 ELSE 0])]

Discharge(t) ==
  [t EXCEPT !.deps = TLCEval([r \in Robots |-> TLCEval([i \in 1..N(t, r) |->
     {d \in t.deps[r][i] : N(t, d[1]) >= d[2]}])])]

EndIncident(t) ==
  IF t.inc.st # "live" THEN t
  ELSE LET over == CASE Handoff = "goals" -> \A r \in t.inc.scope : N(t, r) = 0
                     [] Handoff = "deps" -> \A r \in t.inc.scope : ~Bound(t, r)
                     [] OTHER -> TRUE
       IN IF over THEN [t EXCEPT !.inc = None] ELSE t

----------------------------------------------------------------------------
(* Task lifecycle: next leg, or resume after having stepped aside *)
Motionless(t, r) == N(t, r) > 0 /\ t.rem[r] = 0 /\ t.h[r] = 0
Request(t, r) ==
  IF ~t.init[r] /\ ~Bound(t, r) THEN 1..Min(K, N(t, r))
  ELSE IF t.h[r] < K /\ t.h[r] < N(t, r) THEN {t.h[r] + 1} ELSE {}
WaitsFor(t, r) ==
  IF Motionless(t, r)
  THEN UNION {Blockers(t, r, i) \cup {d[1] : d \in t.deps[r][i]} : i \in Request(t, r)}
  ELSE {}

LastLeg(r) == Len(Legs[r])
Idle(t, r) == t.leg[r] = LastLeg(r) + 1 /\ N(t, r) = 0
AtGoal(t, r) == N(t, r) = 0 /\ Pos(t, r) = Goal(t, r) /\ ~InLive(t, r)
Ends(t, r) == AtGoal(t, r) /\ t.leg[r] = LastLeg(r) /\ r \notin Loop
NextLeg(t, r) == IF t.leg[r] = LastLeg(r) THEN 1 ELSE t.leg[r] + 1
CanLeave(t, r) == AtGoal(t, r) /\ ~Ends(t, r) /\ t.leg[r] <= LastLeg(r)
Wanted(t, r) == \E q \in Robots : r \in WaitsFor(t, q)
CanResume(t, r) ==
  /\ N(t, r) = 0 /\ ~InLive(t, r) /\ ~Contained(t, r) /\ Pos(t, r) # Goal(t, r)
  /\ \/ t.staged[r] = Free
     \/ t.staged[r] # Free /\ AtGoal(t, t.staged[r])
     \/ Wanted(t, r)

\* kernel.refuge: the nearest cell nobody needs.
Stations == UNION {{Legs[r][i] : i \in 1..LastLeg(r)} : r \in Robots}
Refuges(t, r) ==
  LET needed == Stations \cup UNION {{t.path[q][i] : i \in 1..Len(t.path[q])} : q \in Robots}
      from == {e \in DOMAIN Route : e[1] = Pos(t, r) /\ e[2] \notin needed}
  IN {e[2] : e \in {x \in from : \A y \in from : Len(Route[x]) <= Len(Route[y])}}
MustYield(t, r) == Yield /\ Idle(t, r) /\ Wanted(t, r) /\ Refuges(t, r) # {}

\* `who` begins another task phase: robots staged behind it may resume, and a
\* containment that included it is stale (DeadlockController.refresh).
Replanned(t, who) ==
  [t EXCEPT !.staged = TLCEval([r \in Robots |-> IF r \in who \/ @[r] \in who THEN Free ELSE @[r]]),
            !.inc = IF t.inc.st = "drain" /\ t.inc.scope \cap who # {} THEN None ELSE @]

Drive(t, who, leg, goal) ==
  LET new(r) == Route[<<Pos(t, r), goal[r]>>]
  IN Replanned(
       [t EXCEPT !.leg = leg, !.goal = goal,
         !.path = TLCEval([r \in Robots |-> IF r \in who THEN new(r) ELSE @[r]]),
         !.deps = TLCEval([r \in Robots |-> IF r \in who THEN NoDeps(new(r)) ELSE @[r]]),
         !.init = TLCEval([r \in Robots |-> IF r \in who THEN FALSE ELSE @[r]])], who)

Tasks(t, go) ==
  LET ends == {r \in Robots : Ends(t, r)}
      leg == TLCEval([r \in Robots |-> IF r \in go THEN NextLeg(t, r)
                                      ELSE IF r \in ends THEN LastLeg(r) + 1 ELSE t.leg[r]])
      u == Drive(t, go \cup ends, leg,
             TLCEval([r \in Robots |-> IF r \in go THEN Legs[r][leg[r]] ELSE t.goal[r]]))
      away == {r \in Robots : MustYield(u, r)}
      w == Drive(u, away, u.leg,
             TLCEval([r \in Robots |-> IF r \in away THEN CHOOSE c \in Refuges(u, r) : TRUE
                                      ELSE u.goal[r]]))
  IN Drive(w, {r \in Robots : CanResume(w, r)}, w.leg, w.goal)

----------------------------------------------------------------------------
(* Admission: ordinary plans first, then plans with obligations *)
Coordinated(t, r) == N(t, r) > 0 /\ ~Contained(t, r) /\ (Bound(t, r) \/ InLive(t, r))
Ordinary(t, r) == N(t, r) > 0 /\ ~Contained(t, r) /\ ~Coordinated(t, r)

RECURSIVE Normal(_, _)
Normal(i, t) ==
  IF i > Len(Order) THEN t
  ELSE LET r == Order[i]  want == Request(t, r) IN
       IF ~Ordinary(t, r) \/ \E a \in want : Blockers(t, r, a) # {} THEN Normal(i + 1, t)
       ELSE Normal(i + 1, [t EXCEPT !.h[r] = @ + Cardinality(want), !.init[r] = TRUE])

RECURSIVE Layered(_, _, _)
Layered(n, t, stop) ==
  IF n = K * Len(Order) THEN t
  ELSE LET r == Order[(n % Len(Order)) + 1]  i == t.h[r] + 1 IN
       IF r \in stop \/ ~Coordinated(t, r) \/ i > K \/ i > N(t, r) THEN Layered(n + 1, t, stop)
       ELSE IF \/ t.deps[r][i] # {} /\ "ignore-deps" \notin Mut
               \/ Blockers(t, r, i) # {}
            THEN Layered(n + 1, t, stop \cup {r})
            ELSE Layered(n + 1, [t EXCEPT !.h[r] = i, !.init[r] = TRUE], stop)

Eligible(t, r) == t.h[r] > 0 /\ t.rem[r] = 0 /\ t.deps[r][1] = {}

----------------------------------------------------------------------------
(* Detection, confirmation, planning and splice at the end of the tick *)
Edges(t) == TLCEval(UNION {{<<r, q>> : q \in WaitsFor(t, r)} : r \in Robots})
RECURSIVE Upstream(_, _)
Upstream(S, edges) ==
  LET T == S \cup {e[1] : e \in {x \in edges : x[2] \in S}}
  IN IF T = S THEN S ELSE Upstream(T, edges)
\* r and q block each other: each lies upstream of the other.
Cores(t, edges) ==
  {C \in {{q \in Upstream({r}, edges) : r \in Upstream({q}, edges)} : r \in Robots} :
     Cardinality(C) > 1}
Closing(t) == IF "open-scope" \in Mut THEN {} ELSE Obligations(t)

Openings(t) ==
  IF t.inc.st # "none" THEN {t.inc}
  ELSE IF AnyScope
  THEN {None} \cup {[st |-> "drain", scope |-> S] :
         S \in {X \in SUBSET {r \in Robots : N(t, r) > 0} :
                  Cardinality(X) > 1 /\ Upstream(X, Closing(t)) = X}}
  ELSE LET cores == Cores(t, Edges(t)) IN
       IF cores = {} THEN {None}
       ELSE {[st |-> "drain", scope |-> Upstream(C, Edges(t) \cup Closing(t))] : C \in cores}

Quiescent(t) ==
  \/ \A r \in t.inc.scope : t.rem[r] = 0 /\ t.h[r] = 0
  \/ "no-quiescence" \in Mut
Key(t) == {<<r, Pos(t, r), Goal(t, r)>> : r \in t.inc.scope}
OwnEdges(t) == {e \in Edges(t) : e[1] \in t.inc.scope}

Splice(t, plan) ==
  LET S == t.inc.scope
      u == [t EXCEPT
        !.path = TLCEval([r \in Robots |-> IF r \in S THEN plan.path[r] ELSE @[r]]),
        !.deps = TLCEval([r \in Robots |-> IF r \in S THEN plan.deps[r] ELSE @[r]]),
        !.h = TLCEval([r \in Robots |-> IF r \in S THEN 0 ELSE @[r]]),
        !.init = TLCEval([r \in Robots |-> IF r \in S THEN FALSE ELSE @[r]])]
      \* Outside the group the wait goes on, for the new keeper if the old one has
      \* to make room itself.
      onward(q) == IF q \in S /\ plan.waits[q] # Free THEN plan.waits[q] ELSE q
  IN [u EXCEPT
       !.staged = TLCEval([r \in Robots |-> IF r \in S THEN plan.waits[r] ELSE onward(@[r])]),
       !.inc = IF Handoff = "install" THEN None ELSE [st |-> "live", scope |-> S]]

\* The record after confirmation, together with what went wrong, if anything.
Resolve(t) ==
  LET same == [t |-> t, orphan |-> FALSE, miss |-> {}] IN
  IF t.inc.st # "drain" \/ ~Quiescent(t) THEN same
  ELSE IF Cores(t, OwnEdges(t)) = {} /\ "no-quiescence" \notin Mut
  THEN [same EXCEPT !.t.inc = None]
  ELSE IF Key(t) \notin DOMAIN Oracle THEN [same EXCEPT !.miss = Key(t)]
  ELSE [t |-> Splice(t, Oracle[Key(t)]), miss |-> {},
        orphan |-> \E e \in Obligations(t) : e[1] \notin t.inc.scope /\ e[2] \in t.inc.scope]

----------------------------------------------------------------------------
Tick ==
  /\ miss = {} /\ ~orphan
  /\ LET a == EndIncident(Discharge(Complete(s))) IN
     \E go \in SUBSET {r \in Robots : CanLeave(a, r)} :
       /\ Eager => go = {r \in Robots : CanLeave(a, r)}
       /\ LET b == Layered(0, Normal(1, Tasks(a, go)), {})
              on == {r \in Robots : Eligible(b, r)} IN
          \E dur \in [on -> Durations] :
            LET c == [b EXCEPT !.rem = TLCEval([r \in Robots |-> IF r \in on THEN dur[r] ELSE @[r]])] IN
            \E inc \in Openings(c) :
              LET z == Resolve([c EXCEPT !.inc = inc]) IN
              /\ s' = z.t /\ orphan' = z.orphan /\ miss' = z.miss
              /\ z.miss # {} => PrintT(<<"MISS", z.miss>>)

Next == Tick
Spec == Init /\ [][Next]_vars
FairSpec == Spec /\ WF_vars(Next)     \* only: time goes on

----------------------------------------------------------------------------
(* Safety.  Motion is judged by positions and running actions alone. *)
Running == {r \in Robots : s.rem[r] > 0}
VertexExclusion == \A r, q \in Robots : r # q => Pos(s, r) # Pos(s, q)
MotionExclusion ==
  \A r \in Running : \A q \in Robots \ {r} :
    /\ s.path[r][2] # Pos(s, q)
    /\ q \in Running => /\ s.path[r][2] # s.path[q][2]
                        /\ {Pos(s, r), s.path[r][2]} # {Pos(s, q), s.path[q][2]}
ExclusiveClaims ==
  \A r, q \in Robots : r # q => Held(s, r) \cap (Held(s, q) \cup {V(Pos(s, q))}) = {}
RunningAuthorized == \A r \in Running : s.h[r] > 0 /\ s.deps[r][1] = {}
AuthorityBounded == \A r \in Robots : s.h[r] <= Min(K, N(s, r))
NoOrphan == ~orphan
OracleComplete == miss = {}

(* A transaction may only touch robots inside its scope. *)
OutsidersUntouched ==
  [][\A r \in Robots : (s.inc.st = "drain" /\ s'.inc.st # "drain" /\ r \notin s.inc.scope
        /\ s.rem[r] > 1) => s'.path[r] = s.path[r] /\ s'.leg[r] = s.leg[r]]_vars

(* Progress *)
Done(r) == s.leg[r] = LastLeg(r) + 1
AllDone == \A r \in Robots : Done(r)
EventuallyDone == <>AllDone
Others == \A r \in Robots \ Loop : Done(r)
OthersEventuallyDone == <>Others

\* If a whole tick changes nothing although somebody wants to move, the reason is
\* one of the two shapes the controller can act on: a hard cycle, or a robot
\* without a wish.  (Right after a splice nothing is authorized yet either, but
\* the next tick changes that.)
Still(t) == \A r \in Robots : t.rem[r] = 0 /\ t.h[r] = 0
Wishless(t) == \E r \in Robots : N(t, r) = 0 /\ \E q \in Robots : r \in WaitsFor(t, q)
StuckIsExplained ==
  [][(/\ Still(s) /\ Still(s') /\ s'.path = s.path /\ s'.inc.st = "none"
      /\ \E r \in Robots : Motionless(s', r))
     => Cores(s', Edges(s')) # {} \/ Wishless(s')]_vars

(* Reachability probes, EXPECTED to be violated *)
ProbeSecondSplice ==   \* a splice while older obligations are still open
  ~(\E r \in Robots : Bound(s, r) /\ s.inc.st = "drain")
ProbeHandoffWithAuthority ==
  ~(Handoff = "deps" /\ s.inc.st = "live" /\ \E r \in s.inc.scope : s.rem[r] > 0)
ProbeStaged == \A r \in Robots : s.staged[r] = Free
=============================================================================
