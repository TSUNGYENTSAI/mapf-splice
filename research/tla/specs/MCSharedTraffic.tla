-------------------------- MODULE MCSharedTraffic --------------------------
(* Finite instances for SharedTraffic; see Instances.tla for the paths. *)
EXTENDS SharedTrafficProps, Instances

AllIds == {"R1", "R2", "R3", "R4"}
Unit == [r \in AllIds |-> {1}]        \* every action takes one tick
OneOrTwo == [r \in AllIds |-> {1, 2}] \* any deterministic 0/1 extra-tick schedule

\* The dependency edit of test_zero_authority_zero_grant_stalls_without_retry:
\* the first free robot now waits for the last action of R1.  Not compile_adg
\* output, and rejected by RecoveryProposal, so this is a robustness fixture.
StallDeps == [Pair_RecDeps EXCEPT !["R2"][1] = {<<"R1", 2>>}]
=============================================================================
