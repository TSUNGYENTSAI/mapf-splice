------------------------------ MODULE Handoff ------------------------------
(* The ownership protocol between successive recoveries, without a map and  *)
(* without ticks: every step may happen at any time, messages may be late,  *)
(* repeated or for a plan that no longer exists.                            *)
(*                                                                          *)
(* A plan is a generation number and a list of steps still to do.  Moving   *)
(* needs authority for the current generation.  A step may owe a step of    *)
(* another plan: "q has at most n steps left".  Whether routes collide is   *)
(* not modelled here; that is Lifecycle.tla.                                *)
EXTENDS Integers, FiniteSets, TLC

CONSTANTS
  Robots,
  Groups,  \* scopes the detector may suspect, right or wrong
  Steps,   \* steps per task
  Jobs,    \* tasks per robot; a new one is a new plan without any recovery
  MaxGen,  \* bound on plan generations per robot
  Fails,   \* incidents that may end without a plan before giving up
  Mut      \* deliberate defects and removed assumptions

VARIABLES
  gen,       \* current plan generation of each robot
  job,       \* number of the current task
  born,      \* generation in which the current task began
  left,      \* steps left in the current task
  owes,      \* owes[r]: {<<step, q, generation of q, steps q may have left>>}
  auth,      \* authority for the next step: {<<robot, generation>>}
  body,      \* Still, or the <<robot, generation, left>> it physically executes
  arrived,   \* completion reports; never removed, so each may come again, late
  incident,  \* {} or the scope being replanned
  answers,   \* solver answers <<scope, snapshot, incident number>>, never removed
  fails,     \* incidents that ended without a plan
  misfit     \* history: a plan was installed that was computed for other places

vars == <<gen, job, born, left, owes, auth, body, arrived, incident, answers, fails, misfit>>

Still == <<>>
Next3(r) == <<r, gen[r], left[r]>>
Done(r) == left[r] = 0
Open(r) == {o \in owes[r] : o[1] <= left[r]}  \* obligations of steps still to do
Met(o) == gen[o[2]] = o[3] /\ left[o[2]] <= o[4]
Escalated == fails = Fails

Init ==
  /\ gen = [r \in Robots |-> 1] /\ job = gen /\ born = gen
  /\ left = [r \in Robots |-> Steps]
  /\ owes = [r \in Robots |-> {}] /\ auth = {}
  /\ body = [r \in Robots |-> Still] /\ arrived = {}
  /\ incident = {} /\ answers = {} /\ fails = 0 /\ misfit = FALSE

(* ---- ordinary execution ---- *)
Grant(r) ==
  /\ r \notin incident /\ ~Done(r) /\ body[r] = Still /\ <<r, gen[r]>> \notin auth
  /\ \A o \in Open(r) : o[1] = left[r] => Met(o)
  /\ auth' = auth \cup {<<r, gen[r]>>}
  /\ UNCHANGED <<gen, job, born, left, owes, body, arrived, incident, answers, fails, misfit>>
Start(r) ==
  /\ <<r, gen[r]>> \in auth /\ body[r] = Still
  /\ body' = [body EXCEPT ![r] = Next3(r)]
  /\ UNCHANGED <<gen, job, born, left, owes, auth, arrived, incident, answers, fails, misfit>>
Arrive(r) ==
  /\ body[r] # Still /\ body[r] \notin arrived
  /\ arrived' = arrived \cup {body[r]}
  /\ UNCHANGED <<gen, job, born, left, owes, auth, body, incident, answers, fails, misfit>>

\* The next task arrives.  A contained robot has to wait for it.
NextJob(r) ==
  /\ Done(r) /\ job[r] < Jobs /\ r \notin incident /\ gen[r] < MaxGen
  /\ gen' = [gen EXCEPT ![r] = @ + 1] /\ born' = [born EXCEPT ![r] = gen[r] + 1]
  /\ job' = [job EXCEPT ![r] = @ + 1] /\ left' = [left EXCEPT ![r] = Steps]
  /\ owes' = [owes EXCEPT ![r] = {}]
  /\ UNCHANGED <<auth, body, arrived, incident, answers, fails, misfit>>

\* Only a report about the command in progress counts.  Satisfied obligations are
\* dropped in the same step.
Report(m) ==
  LET r == m[1]
      now == [left EXCEPT ![r] = @ - 1]
      met(o) == gen[o[2]] = o[3] /\ now[o[2]] <= o[4]
  IN
  /\ m \in arrived /\ body[r] # Still
  /\ m = body[r] \/ "any-report" \in Mut
  /\ left' = now
  /\ owes' = IF "keep-satisfied" \in Mut THEN owes
             ELSE [q \in Robots |-> {o \in owes[q] : ~met(o)}]
  /\ auth' = auth \ {<<r, gen[r]>>}
  /\ body' = [body EXCEPT ![r] = Still]
  /\ UNCHANGED <<gen, job, born, arrived, incident, answers, fails, misfit>>

(* ---- recovery ---- *)
\* Whoever owes something to a member must be a member.
Closed(scope) == \A r \in Robots \ scope : \A o \in Open(r) : o[2] \notin scope
Contain(scope) ==
  /\ incident = {} /\ ~Escalated
  /\ \A r \in scope : gen[r] < MaxGen /\ ~Done(r)
  /\ Closed(scope) \/ "open-scope" \in Mut
  /\ incident' = scope
  /\ UNCHANGED <<gen, job, born, left, owes, auth, body, arrived, answers, fails, misfit>>
Quiet(scope) == \A r \in scope : body[r] = Still /\ <<r, gen[r]>> \notin auth
Snapshot(scope) == [r \in scope |-> left[r]]
Ask ==
  /\ incident # {}
  /\ Quiet(incident) \/ "no-quiescence" \in Mut
  /\ ~\E a \in answers : a[1] = incident /\ a[3] = <<fails, [r \in incident |-> gen[r]]>>
  /\ answers' = answers \cup
       {<<incident, Snapshot(incident), <<fails, [r \in incident |-> gen[r]]>>>>}
  /\ UNCHANGED <<gen, job, born, left, owes, auth, body, arrived, incident, fails, misfit>>

\* The answer belongs to the open incident.  This is the kernel's object identity;
\* places are not compared, misfit tells whether that would have been necessary.
Mine(a) == a[1] = incident /\ a[3] = <<fails, [r \in incident |-> gen[r]]>>

\* One member goes first, every other one owes its next step to it.  A member that
\* finished while the group drained has no steps, so nobody can be behind it.  That
\* the solver never returns an impossible order is an assumption here.
NewOwes(part, first) ==
  [r \in Robots |->
     IF r \notin part THEN owes[r]
     ELSE IF r = first \/ Done(r) \/ Done(first) THEN {}
     ELSE {<<left[r], first, gen[first] + 1, left[first] - 1>>}]
Install(a) ==
  /\ a \in answers
  /\ Mine(a) \/ ("trust-solver" \in Mut /\ \A r \in a[1] : gen[r] < MaxGen /\ ~Done(r))
  /\ \E first \in a[1] :
       /\ Done(first) => \A r \in a[1] : Done(r)
       /\ LET part == IF "partial" \in Mut THEN {first} ELSE a[1] IN
          /\ gen' = [r \in Robots |-> IF r \in part THEN gen[r] + 1 ELSE gen[r]]
          /\ owes' = NewOwes(part, first)
  /\ misfit' = (misfit \/ a[2] # Snapshot(a[1]))
  /\ incident' = {}
  /\ UNCHANGED <<job, born, left, auth, body, arrived, answers, fails>>
\* The solver found nothing, the suspicion was refuted, or the deadline passed.
\* The last one of these is the typed escalation.
NoPlan(a) ==
  /\ a \in answers /\ Mine(a) /\ incident' = {} /\ fails' = fails + 1
  /\ UNCHANGED <<gen, job, born, left, owes, auth, body, arrived, answers, misfit>>
LetGo ==
  /\ incident # {} /\ incident' = {} /\ fails' = fails + 1
  /\ UNCHANGED <<gen, job, born, left, owes, auth, body, arrived, answers, misfit>>

Next ==
  \/ \E r \in Robots : Grant(r) \/ Start(r) \/ Arrive(r) \/ NextJob(r)
  \/ \E m \in arrived : Report(m)
  \/ \E g \in Groups : Contain(g)
  \/ Ask \/ LetGo
  \/ \E a \in answers : Install(a) \/ NoPlan(a)
Spec == Init /\ [][Next]_vars

(* ---- safety ---- *)
\* Nothing takes plan or authority from under a moving body.
BodyIsCovered ==
  \A r \in Robots : body[r] # Still => body[r] = Next3(r) /\ <<r, gen[r]>> \in auth
AuthorityIsCurrent == \A x \in auth : gen[x[1]] = x[2]
NoOrphan == \A r \in Robots : \A o \in Open(r) : gen[o[2]] = o[3]
\* A step counts as done only if the body did it, in some generation.
WorkIsReal ==
  \A r \in Robots : \A k \in (left[r] + 1)..Steps :
    \E g \in born[r]..gen[r] : <<r, g, k>> \in arrived
PlanFitsPlace == ~misfit
SpliceIsExact ==
  [][gen' # gen /\ job' = job =>
       /\ {r \in Robots : gen'[r] # gen[r]} = incident
       /\ \A r \in incident : gen'[r] = gen[r] + 1
       /\ left' = left /\ body' = body /\ auth' = auth
       /\ \A r \in Robots \ incident : owes'[r] = owes[r]]_vars

(* ---- progress ---- *)
Answer == \E a \in answers : Install(a) \/ NoPlan(a)
Fair ==
  /\ \A r \in Robots : /\ WF_vars(Grant(r)) /\ WF_vars(Start(r)) /\ WF_vars(Arrive(r))
                       /\ WF_vars(Report(body[r])) /\ WF_vars(NextJob(r))
  /\ "silent-solver" \in Mut \/ (WF_vars(Ask) /\ WF_vars(Answer))
  /\ "deadline" \notin Mut \/ WF_vars(LetGo)
FairSpec == Spec /\ Fair
\* MaxGen can cut a robot off before its last task; that is the bound, not the
\* protocol, so such robots only have to finish the task they have.
Finishes == <>(\A r \in Robots : Done(r) /\ (job[r] = Jobs \/ gen[r] = MaxGen))
IncidentEnds == (incident # {}) ~> (incident = {})

(* ---- reachability probes, expected to be violated ---- *)
\* A second splice with a shared member while an older plan is still running.
ProbeChained ==
  ~\E r, q, x \in Robots : gen[r] = 3 /\ gen[q] = 2 /\ gen[x] = 2 /\ q # x
                           /\ ~Done(q) /\ ~Done(x)
ProbeStaleReport == ~\E m \in arrived : body[m[1]] # Still /\ m[2] < gen[m[1]]
ProbeLateAnswer == ~\E a \in answers : a[1] = incident /\ ~Mine(a)
ProbeDisjoint ==
  ~\E a, b \in Groups : a \cap b = {} /\ \A g \in {a, b} : \E r \in g : Open(r) # {}
=============================================================================
