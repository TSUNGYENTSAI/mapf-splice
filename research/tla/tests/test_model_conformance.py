"""Real runs checked by TLC against SharedTraffic.tla, with negative controls."""

from copy import deepcopy

import pytest
from bridge import check_trace, record_run
from instances import four_robot_simulator
from python_evidence import seeded_simulator
from run import CACHE, find_java

from mapf_splice.delay import DeterministicDelaySchedule

pytestmark = pytest.mark.skipif(
    find_java() is None or not (CACHE / "tla2tools.jar").exists(),
    reason="TLA+ tools missing: run `run.py setup`",
)


@pytest.mark.parametrize(
    ("make", "final"),
    [
        (four_robot_simulator, "COMPLETED"),
        (lambda: seeded_simulator(1, 3, 40), "EXECUTING"),
        (
            lambda: seeded_simulator(
                7, 3, 40, delay=DeterministicDelaySchedule(5, 0.4, 1, 2)
            ),
            "EXECUTING",
        ),
    ],
    ids=["checked-in run", "seed 1 mutual wait", "delayed actions"],
)
def test_real_run_is_a_model_behaviour(make, final) -> None:
    instance, states, _ticks = record_run(make(), 60)
    assert states[-1]["rstate"] == final
    assert check_trace(instance, states, 3).accepted


def partial_publication(states) -> int:
    states[1]["gen"]["R3"] -= 1  # R3 keeps the old generation after the splice
    return 1


def stolen_claim(states) -> int:
    index = next(i for i, s in enumerate(states) if s["ledger"] and s["pc"] == "start")
    resource, _robot, _gen, _action = sorted(states[index]["ledger"], key=repr)[0]
    states[index]["ledger"].add((resource, "R3", 3, 0))
    return index


def early_completion(states) -> int:
    index = next(i for i, s in enumerate(states) if s["rstate"] == "EXECUTING")
    states[index]["done"]["R1"] += 1
    return index


@pytest.mark.parametrize(
    "tamper", [partial_publication, stolen_claim, early_completion]
)
def test_corrupted_trace_is_rejected_at_the_corrupted_record(tamper) -> None:
    instance, states, _ticks = record_run(four_robot_simulator(), 60)
    states = deepcopy(states)
    index = tamper(states)
    verdict = check_trace(instance, states, 3)
    assert not verdict.accepted
    assert verdict.matched == index
