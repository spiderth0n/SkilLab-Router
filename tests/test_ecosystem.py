import pytest

from skillab_router.ecosystem import hub_available, lint_skill_folder, routing_cases, write_cases_yaml

from .conftest import SKILL_MD


def test_routing_cases_round_trip(router, tmp_path):
    cases = routing_cases(router, ["create an incident postmortem", "tell me a joke about penguins"])
    assert cases[0]["expect"]["uses_skill"] == "postmortem" and cases[1]["expect"]["uses_skill"] is False
    import yaml

    p = write_cases_yaml(cases, tmp_path / "cases.yaml")
    assert yaml.safe_load(p.read_text(encoding="utf-8"))["cases"][0]["id"] == "route-001"


@pytest.mark.skipif(not hub_available(), reason="SkilLab-hub not installed (pip install .[ecosystem])")
def test_hub_lints_a_skill_folder(tmp_path):
    d = tmp_path / "cold-email"
    d.mkdir()
    (d / "SKILL.md").write_text(SKILL_MD, encoding="utf-8")
    rep = lint_skill_folder(d)
    assert rep["name"] == "cold-email" and isinstance(rep["issues"], list)
