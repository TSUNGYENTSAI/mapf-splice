"""The experiment matrix.  Expected outcomes are declared here, before a run.

``expect`` is either ``"pass"`` (complete search, no violation) or the name of
the one property that must be violated.  Anything else is a runner failure.
"""

from __future__ import annotations

from dataclasses import dataclass

PASS = "pass"


@dataclass(frozen=True)
class Experiment:
    id: str
    group: str  # baseline | probe | mutation | survivor | progress | robustness
    module: str
    constants: dict[str, str]
    expect: str
    invariants: tuple[str, ...] = ()
    properties: tuple[str, ...] = ()
    spec: str = "Spec"
    quick: bool = False
    timeout: int = 300
    note: str = ""
    heavy: bool = False  # scheduled first, with twice the workers

    def cfg(self) -> str:
        lines = [f"\\* {self.group}: expected outcome = {self.expect}"]
        if self.note:
            lines.append(f"\\* {self.note}")
        lines += [f"SPECIFICATION {self.spec}", "CONSTANTS"]
        for key, value in self.constants.items():
            # "<-" substitutes a definition from the MC module, "=" a literal.
            if value.startswith("@"):
                lines.append(f"  {key} <- {value[1:]}")
            else:
                lines.append(f"  {key} = {value}")
        if self.invariants:
            lines.append("INVARIANTS " + " ".join(self.invariants))
        if self.properties:
            lines.append("PROPERTIES " + " ".join(self.properties))
        lines.append("CHECK_DEADLOCK TRUE")
        return "\n".join(lines) + "\n"


def mut(*names: str) -> str:
    return "{" + ", ".join(f'"{n}"' for n in names) + "}"


# --- Model A: SpliceInstall -----------------------------------------------------

A_INV = ("TypeOK", "ObsConsistent", "AllOrNothing", "BookkeepingAgrees")
A_PROP = (
    "SuccessContract",
    "RejectionContract",
    "PublishedFactsFresh",
    "PublishedIdentityCurrent",
)


def splice(**over: str) -> dict[str, str]:
    base = {
        "ScopeSeq": "@Three",
        "Outsiders": '{"R4"}',
        "Cores": "@CoresThree",
        "Kinds": '{"good", "badDep", "badLast", "fail"}',
        "MaxIncidents": "2",
        "MaxVer": "5",
        "MaxOutVer": "3",
        "Late": "FALSE",
        "Faults": "{}",
        "MaxFaults": "0",
        "ObserveInside": "FALSE",
        "Mut": "{}",
    }
    return base | over


LATE = {"Late": "TRUE", "Faults": "@AllFaults", "MaxFaults": "1"}


def a(id: str, group: str, expect: str, note: str, quick=False, inv=A_INV,
      prop=A_PROP, **over: str) -> Experiment:
    return Experiment(id, group, "MCSpliceInstall", splice(**over), expect,
                      inv, prop, quick=quick, note=note)


FRESHNESS = ("NoIdentity", "NoIncidentRef", "NoVersion", "NoPosition", "NoPhase",
             "NoQuiescence")

SPLICE = [
    a("A-base", "baseline", PASS, "Current tick order, corrupted proposals allowed.",
      quick=True),
    a("A-pair", "baseline", PASS, "Two participants, two faults, late delivery.",
      ScopeSeq="@Two", Cores="@CoreFull2", **(LATE | {"MaxFaults": "2"})),
    a("A-late", "robustness", PASS,
      "Late proposals in any order plus one injected participant fault.", **LATE),
    a("A-mut-no-precheck", "mutation", "AllOrNothing",
      "Validate-as-you-go in-place loop: robot 3 fails after 1 and 2 changed.",
      quick=True, Mut=mut("NoPrecheck")),
    a("A-mut-no-dependency", "mutation", "PublishedFactsFresh",
      "Dependency validation removed.", Mut=mut("NoDependency")),
    a("A-mut-all-freshness", "survivor", PASS,
      "All freshness guards of both layers removed, current tick order.", quick=True,
      Mut=mut(*FRESHNESS, "NoReplacementCheck")),
    a("A-late-no-phase", "mutation", "PublishedFactsFresh",
      "Late delivery. The phase check is the only one without a second layer.",
      quick=True, Mut=mut("NoPhase"), **LATE),
    a("A-late-no-identity-no-ref", "survivor", PASS,
      "Late delivery. Generations differ between incidents, so the version check"
      " still rejects old proposals.",
      Mut=mut("NoIdentity", "NoIncidentRef"), **LATE),
    a("A-late-no-old-proposal-guard", "mutation", "BookkeepingAgrees",
      "Identity, incident, version and replacement checks all removed: the world"
      " changes, then record_install_success raises.",
      Mut=mut("NoIdentity", "NoIncidentRef", "NoVersion", "NoReplacementCheck"),
      Late="TRUE"),
    a("A-late-no-version", "survivor", PASS,
      "Late delivery. Second layer in replace_plan_group still rejects.",
      Mut=mut("NoVersion"), **LATE),
    a("A-late-no-version-both", "mutation", "SuccessContract",
      "Late delivery, both layers removed.",
      Mut=mut("NoVersion", "NoReplacementCheck"), **LATE),
    a("A-late-no-position", "survivor", PASS,
      "Late delivery. Second layer in replace_plan_group still rejects.",
      Mut=mut("NoPosition"), **LATE),
    a("A-late-no-position-both", "mutation", "PublishedFactsFresh",
      "Late delivery, both layers removed.",
      Mut=mut("NoPosition", "NoReplacementCheck"), **LATE),
    a("A-late-no-quiescence", "survivor", PASS,
      "Late delivery. Second layer in replace_plan_group still rejects.",
      Mut=mut("NoQuiescence"), **LATE),
    a("A-late-no-quiescence-both", "mutation", "PublishedFactsFresh",
      "Late delivery, both layers removed.",
      Mut=mut("NoQuiescence", "NoReplacementCheck"), **LATE),
    a("A-mut-in-place", "survivor", PASS,
      "Live in-place writes after full pre-validation, no interruption.",
      Mut=mut("InPlace")),
    a("A-observe-inside", "robustness", "ObsConsistent",
      "An observer between the two stores of replace_plan_group. Not reachable in"
      " the single-threaded runtime.", ObserveInside="TRUE"),
]

for probe, over in {
    "ProbeInstalled": {},
    "ProbeCoreSmaller": {},
    "ProbeSecondIncident": {},
    "ProbePlanFailed": {},
    "ProbeBadDependency": {},
    "ProbeStaleOld": LATE,
    "ProbeStaleVersion": LATE,
    "ProbeStalePosition": LATE,
    "ProbePhaseChanged": LATE,
    "ProbeNotQuiescent": LATE,
}.items():
    SPLICE.append(
        a(f"A-{probe}", "probe", probe, "Witness search, violation is the witness.",
          quick=probe == "ProbeInstalled", inv=(probe,), prop=(), **over)
    )

# --- Model B: SharedTraffic -----------------------------------------------------

B_INV = ("TypeOK", "VertexExclusion", "MotionExclusion", "SingleOwner",
         "CurrentOwner", "RunningCovered", "RunningDepsDone", "BoundedPrefix",
         "StallUnreachable")
B_PROP = ("GrantsWereFree", "CompletionOnTime", "InitialWindowAtomic",
          "InstallMeetsContract", "StallOnlyWhenInternal", "DeadIsForever")


def traffic(instance: str, **over: str) -> dict[str, str]:
    names = ("Order", "Participants", "RecPath", "RecDeps", "Work", "Pos0", "Gen0",
             "Done0", "Rem0", "Held0", "HasPlan0", "Inited0",
             "LoopFrom")
    base = {name: f"@{instance}_{name}" for name in names} | {
        "K": "3",
        "Durations": "@OneOrTwo",
        "Release": '"any"',
        "Recurrent": "FALSE",
        "StaleEvents": "FALSE",
        "RecoveryFirst": "FALSE",
        "Mut": "{}",
    }
    return base | over


def b(id: str, group: str, instance: str, expect: str, note: str, quick=False,
      inv=B_INV, prop=B_PROP, spec="Spec", heavy=False, **over: str) -> Experiment:
    return Experiment(id, group, "MCSharedTraffic", traffic(instance, **over), expect,
                      inv, prop, spec=spec, quick=quick, note=note, heavy=heavy)


def live(id: str, instance: str, prop: str, expect: str, note: str, quick=False,
         group="progress", heavy=False, **over: str) -> Experiment:
    return b(id, group, instance, expect, note, quick, inv=(), prop=(prop,),
             spec="FairSpec", heavy=heavy, **over)


EAGER = {"Release": '"eager"'}
SHUTTLE = {"Release": '"eager"', "Recurrent": "TRUE"}
STALL = {"RecDeps": "@StallDeps"}
UNIT = {"Durations": "@Unit"}
NO_STALL_INV = B_INV[:-1]
PHYSICAL = ("TypeOK", "VertexExclusion", "MotionExclusion", "SingleOwner",
            "CurrentOwner", "RunningCovered", "BoundedPrefix")

TRAFFIC = [
    b("B-pair", "baseline", "Pair", PASS, "Two participants only.", quick=True),
    b("B-pair-visit", "baseline", "PairVisit", PASS, "Outsider blocks, then leaves."),
    b("B-pair-headon", "baseline", "PairHeadOn", PASS, "Outsider meets R1 head-on.",
      quick=True),
    b("B-pair-headon-k1", "baseline", "PairHeadOn", PASS, "K = 1.", K="1"),
    b("B-pair-headon-k2", "baseline", "PairHeadOn", PASS, "K = 2.", K="2"),
    b("B-pair-shuttle", "baseline", "PairShuttle", PASS,
      "Repeating outsider, generation modulo 2.", **SHUTTLE),
    b("B-hero", "baseline", "Hero", PASS, "Checked-in four-robot run, no new task."),
    b("B-hero-next", "baseline", "HeroNextTask", PASS,
      "Four robots, R4 gets its next task at any tick, all 1/2-tick schedules.",
      heavy=True),
    b("B-pair-parks", "baseline", "PairParks", PASS, "Outsider parks on the route."),
    b("B-spur", "baseline", "Spur", PASS,
      "Existing external-block pytest fixture, four robots.", **EAGER),
    # mutations, same checks and inputs as a baseline above
    b("B-mut-bypass-ledger", "mutation", "HeroNextTask", "SingleOwner",
      "Recovery ignores claims of non-participants.", Mut=mut("BypassLedger")),
    b("B-mut-bypass-occupancy", "mutation", "PairHeadOn", "GrantsWereFree",
      "Recovery ignores bodies of non-participants.", quick=True,
      Mut=mut("BypassOccupancy")),
    b("B-mut-granted-dep", "survivor", "Hero", PASS,
      "Admission and executor accept a merely granted predecessor. Equivalent:"
      " a granted departure means the predecessor still occupies or claims the cell.",
      inv=PHYSICAL, Mut=mut("GrantedDep", "StartIgnoresDeps")),
    b("B-mut-no-deps-physical", "survivor", "PairHeadOn", PASS,
      "All cross-robot dependency checks removed: still no collision.",
      inv=PHYSICAL, Mut=mut("NoCrossDep", "StartIgnoresDeps")),
    live("B-mut-no-deps-progress", "Pair", "EventuallyCompleted",
         "EventuallyCompleted", "The same mutant blocks itself forever.",
         group="mutation", quick=True, Mut=mut("NoCrossDep", "StartIgnoresDeps")),
    live("B-mut-no-deps-hero", "Hero", "EventuallyCompleted", PASS,
         "The same mutant is invisible on the reference scenario.",
         group="survivor", Mut=mut("NoCrossDep", "StartIgnoresDeps")),
    b("B-mut-no-deps-running", "mutation", "Pair", "RunningDepsDone",
      "The same mutant against the dependency invariant itself.",
      Mut=mut("NoCrossDep", "StartIgnoresDeps")),
    b("B-mut-external-stalls", "mutation", "PairHeadOn", "StallUnreachable",
      "An external wait is classified as terminal.", quick=True,
      Mut=mut("ExternalStalls")),
    b("B-mut-stall-ignores-running", "mutation", "Hero", "StallUnreachable",
      "Stall ignores running and committed work.", Mut=mut("StallIgnoresRunning")),
    b("B-mut-release-at-start", "mutation", "Pair", "RunningCovered",
      "Claims released when the action starts.", Mut=mut("ReleaseAtStart")),
    b("B-mut-partial-normal", "mutation", "PairHeadOn", "InitialWindowAtomic",
      "Normal admission grants a partial first window.", Mut=mut("PartialNormal")),
    b("B-stale-events", "robustness", "PairVisit", PASS,
      "Injected completions of the replaced generation are rejected.",
      StaleEvents="TRUE"),
    b("B-mut-no-gen-check", "mutation", "PairVisit", "CompletionOnTime",
      "Injected stale completions, generation check removed.",
      StaleEvents="TRUE", Mut=mut("NoGenCheck")),
    # the terminal-stall fixture
    b("B-stall-criteria", "robustness", "Pair", PASS,
      "Corrupted dependency: the stall is reached only by the documented rule.",
      inv=NO_STALL_INV, **STALL),
    b("B-stall-terminal", "robustness", "Pair", "StallIsTerminal",
      "UNMODIFIED mechanism, corrupted dependency: refresh() drops the stall.",
      quick=True, inv=NO_STALL_INV, prop=("StallIsTerminal",), **STALL),
    b("B-stall-held", "robustness", "Pair", PASS,
      "Candidate fix: a stalled incident is kept and its plans stay out of normal"
      " admission.", inv=NO_STALL_INV, prop=("StallIsTerminal",),
      Mut=mut("StallHeld"), **STALL),
    # progress
    live("L-pair", "Pair", "EventuallyCompleted", PASS, "No outsider."),
    live("L-hero", "Hero", "EventuallyCompleted", PASS,
         "Finite outsider work that ends clear of the recovery."),
    live("L-spur", "Spur", "EventuallyCompleted", PASS,
         "The external blocker really releases.", **EAGER),
    live("L-pair-visit", "PairVisit", "EventuallyCompleted", PASS,
         "The external blocker really releases.", quick=True),
    live("L-headon", "PairHeadOn", "EventuallyCompleted", "EventuallyCompleted",
         "Mutual wait with an outsider: finite work, never completes.", quick=True),
    live("L-hero-next", "HeroNextTask", "EventuallyCompleted", "EventuallyCompleted",
         "The mutual wait on the reference map, undelayed actions.", quick=True,
         **UNIT),
    live("L-hero-next-recovery-first", "HeroNextTask", "EventuallyCompleted",
         "EventuallyCompleted", "Priority reversed: the mutual wait remains.",
         RecoveryFirst="TRUE", **UNIT),
    live("L-headon-recovery-first", "PairHeadOn", "EventuallyCompleted", PASS,
         "Priority reversed, K = 3: this small case is cured.",
         RecoveryFirst="TRUE"),
    live("L-headon-recovery-first-k2", "PairHeadOn", "EventuallyCompleted",
         "EventuallyCompleted", "Priority reversed, K = 2: not cured.",
         RecoveryFirst="TRUE", K="2"),
    live("L-headon-detected", "PairHeadOn", "CompletedOrDetected", PASS,
         "Every non-completing run enters DeadSet.", quick=True),
    live("L-hero-next-detected", "HeroNextTask", "CompletedOrDetected", PASS,
         "Every non-completing run enters DeadSet, all 1/2-tick schedules.",
         heavy=True),
    live("L-parks", "PairParks", "EventuallyCompleted", "EventuallyCompleted",
         "R4 finishes on R1's route and stays: idle blocker."),
    live("L-parks-detected", "PairParks", "CompletedOrDetected",
         "CompletedOrDetected", "Limit of DeadSet: it does not see idle blockers."),
    live("L-shuttle", "PairShuttle", "EventuallyCompleted", "EventuallyCompleted",
         "Recurrent normal traffic, normal admission first: starvation.",
         **SHUTTLE),
    live("L-hero-shuttle", "HeroShuttle", "EventuallyCompleted",
         "EventuallyCompleted", "Starvation on the reference map, synthetic backlog.",
         quick=True, **SHUTTLE, **UNIT),
    b("L-hero-shuttle-no-deadlock", "progress", "HeroShuttle", PASS,
      "Safe, and never a circular wait: this is starvation, not deadlock.",
      inv=(*B_INV, "NoMixedDeadlock"), **SHUTTLE, **UNIT),
    live("L-hero-shuttle-recovery-first", "HeroShuttle", "EventuallyCompleted", PASS,
         "Same traffic, recovery admission first.", RecoveryFirst="TRUE",
         **SHUTTLE, **UNIT),
]

for probe, instance in {
    "ProbeCompleted": "HeroNextTask",
    "ProbeExternalWait": "HeroNextTask",
    "ProbeOutsiderMovesDuringRecovery": "HeroNextTask",
    "ProbeOutsiderReplansDuringRecovery": "HeroNextTask",
    "ProbeBothRejected": "HeroNextTask",
    "ProbeFullPrefix": "HeroNextTask",
    "NoMixedDeadlock": "HeroNextTask",
}.items():
    TRAFFIC.append(
        b(f"B-{probe}", "probe", instance, probe,
          "Witness search, violation is the witness.",
          quick=probe == "NoMixedDeadlock", inv=(probe,), prop=(),
          # two running robots that want each other's cell need unequal durations
          **({} if probe == "ProbeBothRejected" else UNIT))
    )
TRAFFIC.append(
    live("B-ProbeRetryNeverCompletes", "PairVisit", "ProbeRetryNeverCompletes",
         "ProbeRetryNeverCompletes",
         "Witness: waits for R4, retries, completes.", group="probe")
)

EXPERIMENTS: tuple[Experiment, ...] = (*SPLICE, *TRAFFIC)
