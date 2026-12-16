from pathlib import Path

import pytest

from skillab_router.harness import load_scenario, run_scenario

SCENARIOS = sorted((Path(__file__).resolve().parents[1] / "examples" / "scenarios").glob("*.yaml"))


@pytest.mark.parametrize("path", SCENARIOS, ids=[p.stem for p in SCENARIOS])
def test_example_scenarios_pass(path):
    rep = run_scenario(load_scenario(path))
    assert rep["passed"], rep


def test_failing_expectation_is_reported():
    rep = run_scenario({"name": "bad", "steps": [{"say": "create an incident postmortem", "expect": {"skill": "cold-email", "tier": "coding"}}]})
    assert not rep["passed"] and len(rep["steps"][0]["errors"]) == 2


def test_json_scenario(tmp_path):
    p = tmp_path / "s.json"
    p.write_text('{"name": "j", "steps": [{"say": "hello", "expect": {"intent": "greeting"}}]}', encoding="utf-8")
    assert run_scenario(load_scenario(p))["passed"]
