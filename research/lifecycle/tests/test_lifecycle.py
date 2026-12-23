"""Steps 2 and 3: second interventions, blockers, escalation, late messages."""

from dataclasses import replace

import kernel
import pytest
from adapter import EventSimulator, Plant
from kernel import POLICIES, LifecycleSimulator, orphans, todo
from runner import ROOT, Job, build, check_safety, run

from mapf_splice.domain import TaskStatus
from mapf_splice.scenario import load_scenario

MAPS = "research/lifecycle/scenarios/"
LATE = {p: ((21, p, "D1"),) for p in ("P1", "P2", "P3", "P4")}


def drive(job: Job, ticks: int = 400):
    sim = build(job)
    while sim.world.tick < ticks:
        sim.tick()
        check_safety(sim)
        tasks = sim.world.tasks.values()
        if sim.world.tick > job.release_until and all(
            t.status is TaskStatus.COMPLETED for t in tasks
        ):
            break
    return sim


# --- the handoff alone


@pytest.mark.parametrize("pickup", ["P1", "P3"])
def test_second_recovery_starts_before_the_first_one_reached_its_goals(pickup) -> None:
    """Policy F alone: v0.1 planner, no generated goal, nothing scripted."""
    job = Job("F", 0, extra=LATE[pickup], release_until=21)
    sim = build(job)
    first = goals = None
    while True:
        sim.tick()
        check_safety(sim)
        installs = [e for e in sim.log if e["event"] == "install"]
        if installs and first is None:
            first = {r: sim.world.robots[r].plan_version for r in installs[0]["scope"]}
            goals = {r: sim.world.plans[r].task_id for r in first}
        if len(installs) == 2:
            break
    assert installs[0]["scope"] == ["R1", "R2", "R3"]
    assert installs[1]["scope"] == ["R1", "R4"]
    # R1 had not reached the goal of the first recovery, and kept its task.
    assert sim.world.robots["R1"].plan_version == first["R1"] + 1
    assert sim.world.plans["R1"].task_id == goals["R1"]
    done = {t.id for t in sim.world.tasks.values() if t.status is TaskStatus.COMPLETED}
    for _ in range(60):
        sim.tick()
        check_safety(sim)
    tasks = sim.world.tasks
    assert tasks["T1"].status is TaskStatus.COMPLETED and "T1" not in done
    assert not [t for t in tasks if t.startswith("Y")]


def test_v01_never_gets_there() -> None:
    row = run(Job("A", 0, extra=LATE["P1"], release_until=21))
    assert (row["verdict"], row["installs"]) == ("frozen", 1)
    assert row["detail"] == "cycle with incident robots"


@pytest.mark.parametrize("name", ["F++ !keep-satisfied"])
def test_releasing_without_discharging_leaves_dangling_references(name) -> None:
    rows = [run(Job(name, s, release_until=40)) for s in range(6)]
    assert {"unsafe"} == {r["verdict"] for r in rows}
    assert all("orphaned obligation" in r["detail"] for r in rows)


def test_paths_are_disjoint_once_no_obligation_is_left() -> None:
    """Why a finished ordering needs no incident any more: two unfinished plans of
    one splice that owe each other nothing share no future cell."""
    checked = 0
    for seed in range(12):
        sim, group = build(Job("F++", seed, random_start=True, release_until=80)), {}
        for _ in range(140):
            before = len(sim.log)
            sim.tick()
            for e in sim.log[before:]:
                if e["event"] == "install":
                    now = {r: sim.world.robots[r].plan_version for r in e["scope"]}
                    group = {k: v for k, v in group.items()
                             if not {r for r, _ in k} & set(e["scope"])}
                    group[tuple(now.items())] = True
            for members in group:
                plans = [sim.world.plans[r] for r, v in members
                         if r in sim.world.plans and sim.world.plans[r].version == v]
                if any(kernel.cross(a) for p in plans for a in todo(p)):
                    continue
                ground = {p.robot_id: {a.end for a in todo(p)} for p in plans}
                for p in plans:
                    for q in plans:
                        if p.robot_id < q.robot_id:
                            checked += bool(ground[p.robot_id] and ground[q.robot_id])
                            assert not ground[p.robot_id] & ground[q.robot_id]
    assert checked > 100


def test_open_scope_is_caught() -> None:
    rows = [run(Job("F++ !open-scope", s, random_start=True, release_until=150,
                    scenario=MAPS + "ring-six/scenario.json")) for s in range(6)]
    assert "unsafe" in {r["verdict"] for r in rows}


# --- blockers outside the wait cycle


def test_parked_robot_is_reported_with_its_cell() -> None:
    row = run(Job("F++ -yield", 0, extra=LATE["P4"], release_until=21))
    assert row["verdict"] == "escalated"
    assert row["escalations"] == [["blocked-by-occupancy", ["R4"], [["R2", (12, 4)]]]]


def test_later_work_moves_the_parked_robot_without_an_invented_goal() -> None:
    later = ((50, "P3", "D6"), (50, "P2", "D3"), (50, "P1", "D2"))
    row = run(Job("F++ -yield", 0, extra=LATE["P4"] + later, release_until=50))
    assert (row["verdict"], row["yields"]) == ("drained", 0)


def test_yielding_leaves_customer_tasks_alone() -> None:
    job = Job("F++", 0, extra=LATE["P4"], release_until=21)
    start = {t.id: (t.pickup, t.dropoff) for t in build(job).world.tasks.values()}
    sim = drive(job)
    real = {t.id: t for t in sim.world.tasks.values() if not t.id.startswith("Y")}
    assert {i: (real[i].pickup, real[i].dropoff) for i in start} == start
    assert all(t.status is TaskStatus.COMPLETED for t in real.values())
    moved = [e for e in sim.log if e["event"] == "yield"]
    stations = set(load_scenario(ROOT / job.scenario).stations.values())
    assert "R2" in {e["robot"] for e in moved}
    assert not {e["to"] for e in moved} & {(c.row, c.col) for c in stations}


def test_no_place_to_pass_is_escalated_once() -> None:
    job = Job("F++", 0, extra=(), release_until=0,
              scenario=MAPS + "no-passing/scenario.json")
    row = run(job)
    assert (row["verdict"], row["detail"]) == ("escalated", "impossible")
    assert row["solver_calls"] == 1  # same inputs, same failure: no retry
    assert row["completed"] == 0 and row["released"] == 2


def test_spent_budget_is_escalated_not_retried(monkeypatch) -> None:
    """No F++ run of the final version used up its budget; 0 forces this path.  An
    earlier version did, see test_making_room_lasts_until_the_keeper_has_arrived."""
    monkeypatch.setitem(POLICIES, "F++ none", replace(POLICIES["F++"], budget=0))
    row = run(Job("F++ none", 0, extra=LATE["P1"], release_until=21))
    assert (row["verdict"], row["detail"]) == ("escalated", "no-net-progress")
    assert row["installs"] == row["solver_calls"] == 0


# --- late, repeated and foreign messages


def event_sim(seed: int, plant: Plant, policy: str = "F++", **kind) -> EventSimulator:
    sim = build(Job(policy, seed, random_start=True, release_until=80, events=seed))
    assert isinstance(sim, EventSimulator)
    sim.attach(plant)
    for name, value in kind.items():
        setattr(sim, name, value)
    return sim


def test_event_order_and_delay_do_not_break_the_kernel() -> None:
    rows = [run(Job("F++", s, random_start=True, release_until=80, events=s))
            for s in range(8)]
    assert {r["verdict"] for r in rows} == {"drained"}
    assert sum(r["stale_reports"] for r in rows) > 100
    assert sum(r["late"] for r in rows) > 5  # answers after the deadline


def test_same_schedule_seed_same_run() -> None:
    logs = []
    for _ in range(2):
        sim = event_sim(3, Plant(3))
        for _ in range(150):
            sim.tick()
        logs.append((sim.log, sim.trace.events))
    assert logs[0] == logs[1]


def test_accepting_any_report_moves_a_robot_that_did_not_move() -> None:
    with pytest.raises(AssertionError, match="commanded while the robot is elsewhere"):
        for seed in range(5):
            sim = event_sim(seed, Plant(seed), accept_any_report=True)
            for _ in range(200):
                sim.tick()


def test_group_swap_is_a_second_line_against_late_answers() -> None:
    """Without the identity check WorldState.replace_plan_group still refuses."""
    refused = set()
    for seed in range(6):
        sim = event_sim(seed, Plant(seed, solver=(0, 30)), "F++ !trust-solver")
        for _ in range(200):
            sim.tick()
            check_safety(sim)
        refused |= {e["reason"] for e in sim.log if e["event"] == "install-failed"}
    assert any("running plan" in r for r in refused)
    assert any("next generation" in r for r in refused)


def test_silent_robot_keeps_its_ground() -> None:
    """No report, no release: neither time nor recovery takes the cells back."""
    sim = event_sim(1, Plant(1, silent=("R1",)))
    held = None
    for _ in range(300):
        sim.tick()
        check_safety(sim)
        robot = sim.world.robots["R1"]
        if robot.active_action_ref is None:
            assert held is None
            continue
        action = sim.world.action(robot.active_action_ref)
        held = held or action.ref
        assert action.ref == held
        for resource in action.claims:
            assert action.ref in sim.world.reservations.owners(resource)
    assert held is not None


def test_answer_for_an_older_incident_is_refused() -> None:
    policy = replace(POLICIES["F++"], deadline=2)
    sim = LifecycleSimulator.build(
        load_scenario(ROOT / "scenarios/compact-four-robot/scenario.json"), policy,
        horizon=3)
    sim.solver_latency = 5
    for _ in range(40):
        sim.tick()
        check_safety(sim)
    kinds = [e["event"] for e in sim.log]
    assert "solver-deadline" in kinds and "late-result" in kinds
    assert "install" not in kinds
    assert not orphans(sim.world)


def test_making_room_lasts_until_the_keeper_has_arrived() -> None:
    """Seed 20032: waiting for a plan generation let two groups free each other's
    robots for ever.  A keeper that is replanned on its way keeps its robots waiting."""
    row = run(Job("F++", 20032, random_start=True, release_until=300))
    assert row["verdict"] == "drained" and row["worst_repeat"] < 8


def test_nobody_waits_for_a_robot_that_waits() -> None:
    seen = 0
    for seed in range(10):
        sim = build(Job("F++", seed, random_start=True, release_until=150,
                        scenario=MAPS + "single-access/scenario.json"))
        for _ in range(250):
            sim.tick()
            seen += len(sim._staged)
            assert not {k for k, _ in sim._staged.values()} & set(sim._staged)
    assert seen > 500
