"""Balance: the mix math, the check before a skill runs, and the two checks every style-twin package has to pass."""

from __future__ import annotations

import copy
import json

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from skillab_router import auditlog, balance, balancing, pdelay
from skillab_router.api import create_app
from skillab_router.cli import app
from skillab_router.mcp_server import TOOLS, Server
from skillab_router.styletwin import REVIEW, SAMPLE_CANDIDATES, SAMPLE_PROFILE, SAMPLE_VECTOR

DIMS = ("prompting", "coding", "writing", "review", "testing", "architecture")
CODING = ["commit-craft", "tidy-comments", "namekit"]


@pytest.fixture(autouse=True)
def _own_config(monkeypatch, tmp_path):
    for var in ("SKILLAB_BALANCE", "SKILLAB_PDELAY", "SKILLAB_PDELAY_PACKAGE_MS",
                *("SKILLAB_BALANCE_" + k.upper() for k in balance.SETTINGS)):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("SKILLAB_BALANCE_CONFIG", str(tmp_path / "balance.json"))
    monkeypatch.setenv("SKILLAB_PDELAY_CONFIG", str(tmp_path / "p-delay.json"))
    REVIEW.reset()
    yield
    REVIEW.reset()


def vec(conf=1.0, **scores):
    return {"scores": {d: scores.get(d, 0.0) for d in DIMS}, "confidence": dict.fromkeys(DIMS, conf)}


# ---------------------------------------------------------------- the math

@pytest.mark.parametrize("mix,verdict", [
    ({"coding": 1}, "not_judged"), ({"coding": 1, "handy": 1}, "balanced"), ({"coding": 1, "architecture": 1}, "balanced"),
    ({"handy": 2, "coding": 2, "architecture": 1}, "balanced"), ({"coding": 2, "handy": 1}, "flag"),
    ({"coding": 3, "handy": 1}, "refuse"), ({"coding": 2}, "refuse"),
])
def test_verdicts_with_defaults(mix, verdict):
    assert balance.evaluate(mix)["verdict"] == verdict


def test_flags_too_much_coding_and_says_what_to_swap():
    r = balance.evaluate({"coding": 5})
    assert r["over"] == ["coding"] and set(r["under"]) == {"handy", "architecture"}
    assert r["corrective_mix"] == {"target": {"handy": 1, "coding": 2, "architecture": 1, "sentinel": 1},
                                   "remove": {"coding": 3}, "add": {"handy": 1, "architecture": 1, "sentinel": 1}}
    assert "5 of 5 skills are coding (100%, target 29%)" in r["summary"]


def test_target_follows_the_vector():
    cfg = balance.load_config()
    none = balance.target_shares(None, cfg)
    coder = balance.target_shares(vec(coding=1.0), cfg)
    writer = balance.target_shares(vec(writing=1.0, prompting=1.0), cfg)
    assert coder["coding"] > none["coding"] > writer["coding"] and writer["handy"] > none["handy"]
    assert sum(coder.values()) == pytest.approx(1)
    assert balance.target_shares(vec(conf=0.0, coding=1.0), cfg) == pytest.approx(none)  # no confidence: the vector says nothing
    mix = {"coding": 3, "handy": 1}
    assert balance.evaluate(mix, vec(coding=1.0))["verdict"] == "balanced" and balance.evaluate(mix)["verdict"] == "refuse"


def test_following_the_corrective_mix_always_fixes_it():
    for v in (None, vec(coding=1.0), vec(writing=1.0, prompting=1.0), vec(review=1.0, testing=1.0), SAMPLE_VECTOR):
        for n in range(2, 13):
            for t in balance.TIERS:
                fixed = balance.evaluate({t: n}, v)["corrective_mix"]["target"]
                assert sum(fixed.values()) == n
                assert balance.evaluate(fixed, v)["verdict"] == "balanced", (v, n, t, fixed)


def test_settings_from_file_env_and_request(monkeypatch, tmp_path):
    (tmp_path / "balance.json").write_text(json.dumps({"max_share": 0.7, "flag_skew": 0.1, "tier_weights": {"sentinel": 0}}))
    monkeypatch.setenv("SKILLAB_BALANCE_FLAG_SKEW", "0.2")
    cfg = balance.load_config({"max_share": "0.9"})
    assert (cfg["max_share"], cfg["flag_skew"], cfg["refuse_skew"]) == (0.9, 0.2, 0.4)
    assert balance.target_shares(None, cfg)["sentinel"] == 0
    for bad in ({"max_share": 2}, {"min_skills": 1}, {"min_excess": 1.5}, {"flag_skew": float("nan")}, {"nope": 1},
                {"tier_weights": dict.fromkeys(balance.TIERS, 0)}):
        with pytest.raises(ValueError):
            balance.load_config(bad)
    (tmp_path / "balance.json").write_text("{broken")
    with pytest.raises(ValueError):  # a guard never falls back to defaults in silence
        balance.load_config()


# ---------------------------------------------------------------- before a skill runs

def test_off_by_default_then_judges_the_session(router, monkeypatch):
    first = router.route("Name this variable", skill="namekit")
    assert "balance" not in first.to_dict()
    second = router.route("Tidy the comments", session_id=first.session_id, skill="tidy-comments", balance=True)
    rep = second.balance
    assert rep["skills"] == ["namekit", "tidy-comments"] and rep["verdict"] == "refuse"
    assert second.status == "ok" and any(n.startswith("Balance: Too far off balance") for n in second.notes)  # advice only
    ids = [i for v in rep["suggested_skills"].values() for i in v]
    assert ids and all(router.catalog.get(i).tier in rep["corrective_mix"]["add"] for i in ids)
    monkeypatch.setenv("SKILLAB_BALANCE", "on")
    assert router.route("Write a commit", session_id=first.session_id, skill="commit-craft").balance["total"] == 3
    assert router.route("Write a commit", session_id=first.session_id, skill="commit-craft", balance=False).balance is None


def test_a_broken_config_never_stops_a_reply(router, tmp_path):
    (tmp_path / "balance.json").write_text("{broken")
    r = router.route("Name this variable", skill="namekit", balance=True)
    assert r.status == "ok" and r.balance["verdict"] == "error" and any("could not run" in n for n in r.notes)


def test_the_loaded_vector_is_used(router):
    assert balancing.before_run(router, "s", "x", router.catalog.get("namekit"), True)["vector_used"] is False
    REVIEW.load_profile({"style_profile": copy.deepcopy(SAMPLE_PROFILE), "proficiency_vector": copy.deepcopy(SAMPLE_VECTOR),
                         "candidates": copy.deepcopy(SAMPLE_CANDIDATES)})
    assert balancing.before_run(router, "s", "x", router.catalog.get("namekit"), True)["vector_used"] is True


def test_http_cli_and_mcp():
    c = TestClient(create_app())
    assert c.post("/v1/balance", json={"skills": CODING}).json()["verdict"] == "refuse"
    assert c.post("/v1/balance", json={"mix": {"coding": 2, "handy": 2, "architecture": 1}}).json()["verdict"] == "balanced"
    assert c.post("/v1/balance", json={"skills": ["nope"]}).status_code == 404
    assert c.post("/v1/balance", json={"mix": {"baking": 2}}).status_code == 400
    assert c.get("/v1/balance/config").json()["refuse_skew"] == 0.4
    assert c.post("/v1/route", json={"request": "Name this variable", "skill": "namekit", "balance": True}).json()["balance"]["total"] == 1
    assert "balance" in {t["name"] for t in TOOLS} and len(TOOLS) == 28
    assert Server().call("balance", {"skills": CODING})["corrective_mix"]["remove"] == {"coding": 2}
    r = CliRunner().invoke(app, ["balance", "--mix", "coding=4,handy=1", "--fail-on-refuse"])
    assert r.exit_code == 1 and '"verdict": "refuse"' in r.output
    assert CliRunner().invoke(app, ["balance", "--mix", "coding=4,handy=1", "--set", "refuse_skew=0.6", "--fail-on-refuse"]).exit_code == 0
    assert CliRunner().invoke(app, ["balance", "nope"]).exit_code == 2


# ---------------------------------------------------------------- the package step

def test_package_refuses_a_lopsided_twin_even_with_balance_off(monkeypatch):
    monkeypatch.setenv("SKILLAB_BALANCE", "off")
    c = TestClient(create_app())
    c.post("/v1/style-twin/review", json={"accepted": CODING})
    r = c.post("/v1/style-twin/package", json={"delay_ms": 800}).json()
    assert r["requested"] is False and r["balance"]["verdict"] == "refuse" and "3 of 3 skills are coding" in r["reason"]
    assert "style_profile" not in r
    ok = c.post("/v1/style-twin/package", json={"delay_ms": 800, "add_skills": ["meeting-summarization", "architecture-decision-record",
                                                                              "email-drafting"]}).json()
    assert ok["requested"] is (ok["balance"]["verdict"] != "refuse") is True
    assert ok["skill_tiers"]["namekit"] == "coding" and ok["delay_ms"] == 800 and ok["delay_source"] == "request"
    assert c.post("/v1/style-twin/package", json={"delay_ms": 800, "balance": {"max_share": 1, "refuse_skew": 1}}).json()["requested"]
    outcomes = [e["outcome"] for e in auditlog.entries() if e["event"] == "style_twin_package_requested"]
    assert sorted(outcomes) == ["refused", "requested", "requested"]


def test_package_refuses_without_a_delay(monkeypatch, tmp_path):
    REVIEW.review(accepted=["commit-craft"])
    r = REVIEW.package_request()
    assert r["requested"] is False and "no delay is configured" in r["reason"]
    assert REVIEW.package_request(delay_ms=0)["requested"] is False
    assert REVIEW.package_request(delay_ms=300)["delay_ms"] == 300
    monkeypatch.setenv("SKILLAB_PDELAY_PACKAGE_MS", "900")
    assert REVIEW.package_request()["delay_source"] == "config"
    monkeypatch.delenv("SKILLAB_PDELAY_PACKAGE_MS")
    (tmp_path / "p-delay.json").write_text(json.dumps({"package_delay_ms": 700}))
    assert REVIEW.package_request()["delay_ms"] == 700


def test_package_delay_sources():
    cfg = {**pdelay.load_config(), "max_delay_ms": 1000}
    twin = {"proficiency_vector": {"delay_ms": 650}}
    assert pdelay.package_delay(None, twin, cfg) == {"delay_ms": 650, "source": "style_twin"}
    assert pdelay.package_delay(5000, twin, cfg) == {"delay_ms": 1000, "source": "request"}
    with pytest.raises(ValueError, match="no delay is configured"):  # tier defaults never count
        pdelay.package_delay(None, None, cfg)


def test_cli_package_exits_with_an_error():
    REVIEW.review(accepted=CODING)
    r = CliRunner().invoke(app, ["style-twin", "package"])
    assert r.exit_code == 1 and "error: Too far off balance" in r.output and "no delay is configured" in r.output
    r = CliRunner().invoke(app, ["style-twin", "package", "--delay-ms", "800", "--add", "meeting-summarization,architecture-decision-record"])
    assert r.exit_code == 0, r.output
