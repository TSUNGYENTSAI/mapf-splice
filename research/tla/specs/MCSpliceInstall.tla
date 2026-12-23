-------------------------- MODULE MCSpliceInstall --------------------------
(* Finite instances for SpliceInstall. *)
EXTENDS SpliceInstall
Two == <<"R1", "R2">>
Three == <<"R1", "R2", "R3">>
CoreFull2 == {{"R1", "R2"}}
\* compact-four-robot has core = scope; R1<->R2 with R3 upstream is also legal.
CoresThree == {{"R1", "R2", "R3"}, {"R1", "R2"}}
AllFaults == {"replan", "phase", "nudge", "resume"}
=============================================================================
