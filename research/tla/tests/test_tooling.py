"""The study must notice drift and must not mistake tool failures for results."""

import pytest
from experiments import EXPERIMENTS, PASS, Experiment
from instances import TARGET, build, render
from python_mutants import MUTANTS
from run import CONFIGS, classify

COMPLETE = (
    "Model checking completed. No error has been found.\n"
    "10 states generated, 5 distinct states found, 0 states left on queue.\n"
)
PARTIAL = "10 states generated, 5 distinct states found, 3 states left on queue.\n"
VIOLATION = "Error: Invariant SingleOwner is violated.\n"


def experiment(expect: str) -> Experiment:
    return Experiment("x", "baseline", "M", {}, expect, (), ())


def test_generated_instances_match_the_current_solver_and_compiler() -> None:
    assert TARGET.read_text(encoding="utf-8") == render(build())


def test_generated_configs_match_the_matrix() -> None:
    assert {p.name for p in CONFIGS.glob("*.cfg")} == {
        f"{e.id}.cfg" for e in EXPERIMENTS
    }
    for e in EXPERIMENTS:
        assert (CONFIGS / f"{e.id}.cfg").read_text(encoding="utf-8") == e.cfg()


def test_python_mutants_name_existing_experiments() -> None:
    known = {e.id for e in EXPERIMENTS}
    assert {m.model for m in MUTANTS} - {"-"} <= known


@pytest.mark.parametrize(
    ("expect", "code", "text", "status"),
    [
        (PASS, 0, COMPLETE, "ok"),
        ("SingleOwner", 12, VIOLATION, "ok"),
        ("SingleOwner", 0, COMPLETE, "UNEXPECTED_PASS"),
        (PASS, 12, VIOLATION, "WRONG_VIOLATION"),
        ("CurrentOwner", 12, VIOLATION, "WRONG_VIOLATION"),
        (PASS, None, PARTIAL, "TIMEOUT"),
        (PASS, 0, PARTIAL, "TOOL_ERROR"),
        ("SingleOwner", 150, "Parsing or semantic analysis failed.", "TOOL_ERROR"),
        (PASS, 11, "Error: Deadlock reached.\n", "WRONG_VIOLATION"),
    ],
)
def test_outcomes_are_not_confused(expect, code, text, status) -> None:
    assert classify(experiment(expect), code, text)[0] == status
