------------------------- MODULE TraceSharedTraffic -------------------------
(***************************************************************************)
(* Is a recorded Python run a behavior of SharedTraffic?                   *)
(*                                                                         *)
(* bridge.py generates TraceData.tla from a real simulator run: the static *)
(* instance and one record per aligned checkpoint.  TLC then searches for  *)
(* model steps that reproduce the records in order.  Two model states have *)
(* no Python checkpoint and are hidden:                                    *)
(*   - pc = "admitR": Python records only after both admissions;           *)
(*   - nothing else.                                                       *)
(* The run is accepted iff TLC can violate NotAccepted.                    *)
(***************************************************************************)
EXTENDS SharedTraffic, TraceData

VARIABLE l   \* number of trace records already matched

Matches(s, p, g, lg, h, d, rm, lk, ini, rs, phase) ==
  /\ phase = s.pc /\ p = s.pos /\ rs = s.rstate /\ lk = s.ledger
  \* Once the incident is released Python also advances the participants'
  \* tasks; that is outside SharedTraffic.
  /\ rs # "COMPLETED" =>
       g = s.gen /\ lg = s.leg /\ h = s.has /\ d = s.done /\ rm = s.rem /\ ini = s.inited

TraceInit ==
  /\ Init /\ l = 1
  /\ Matches(Trace[1], pos, gen, leg, has, done, rem, ledger, inited, rstate, pc)

TraceNext ==
  /\ l < Len(Trace) /\ Next
  /\ IF pc' = "admitR" THEN l' = l
     ELSE /\ l' = l + 1
          /\ Matches(Trace[l + 1], pos', gen', leg', has', done', rem', ledger',
                     inited', rstate', pc')

TraceSpec == TraceInit /\ [][TraceNext]_<<vars, l>>
NotAccepted == l < Len(Trace)
=============================================================================
