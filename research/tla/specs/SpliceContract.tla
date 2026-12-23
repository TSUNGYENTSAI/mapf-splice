--------------------------- MODULE SpliceContract ---------------------------
(***************************************************************************)
(* The one interface shared by both models.  A "world" is a function from  *)
(* robot id to                                                             *)
(*   [pos, ver, planVer, task, phase, body]                                *)
(* where ver is Robot.plan_version, planVer is Plan.version and body names *)
(* the plan content.                                                       *)
(*                                                                         *)
(* SpliceInstall checks that its staged, multi-step installation satisfies *)
(* this contract at every observable checkpoint.  SharedTraffic uses one   *)
(* indivisible Install step and checks the same contract on that step, so  *)
(* atomicity in SharedTraffic is an ASSUMPTION discharged by SpliceInstall.*)
(***************************************************************************)
EXTENDS Integers

\* World.robots and World.plans agree on every generation.
WorldConsistent(w) == \A r \in DOMAIN w : w[r].ver = w[r].planVer

\* All-or-nothing success: exactly the scope moves v -> v+1.
SpliceApplied(pre, post, scope) ==
  /\ DOMAIN post = DOMAIN pre
  /\ \A r \in scope :
       /\ post[r].ver = pre[r].ver + 1
       /\ post[r].planVer = pre[r].ver + 1
       /\ post[r].body # pre[r].body
       /\ post[r].pos = pre[r].pos
       /\ post[r].task = pre[r].task
       /\ post[r].phase = pre[r].phase
  /\ \A r \in DOMAIN pre \ scope : post[r] = pre[r]
=============================================================================
