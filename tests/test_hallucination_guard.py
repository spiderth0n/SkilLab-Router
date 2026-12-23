"""Hallucination Guard: checked against the real bundled catalog and this package's own tools and commands."""
from __future__ import annotations

import json

import pytest

from skillab_router import __version__, guarding
from skillab_router import hallucination_guard as hg
from skillab_router.catalog import load_catalog
from skillab_router.config import RouterConfig
from skillab_router.mcp_server import TOOLS, Server
from skillab_router.router import Router

REQ = "Write a cold email to a new sales lead."


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("SKILLAB_HALLUCINATION_GUARD_CONFIG", str(tmp_path / "guard.json"))
    for k in ("SKILLAB_HALLUCINATION_GUARD", "SKILLAB_HALLUCINATION_GUARD_STRICT"):
        monkeypatch.delenv(k, raising=False)


@pytest.fixture(scope="module")
def cat():
    return load_catalog("bundled")


def by_status(rep, status):
    return [c["claim"] for c in rep["claims"] if c["status"] == status]


# ------------------------------------------------------------------ true positives
@pytest.mark.parametrize("text,claim", [
    ("Routed to the quantum-invoice-wizard skill.", "quantum-invoice-wizard"),
    ("I used the `invoice-wizard` skill for this.", "invoice-wizard"),
    ("Skills used: `cold-email`, `fake-closer`.", "fake-closer"),
    ("I ran the Quantum Invoice Wizard skill.", "Quantum Invoice Wizard"),
    ("The SkilLab library has 900 skills.", "900 skills"),
    ("The catalog holds 1,373 skills.", "1,373 skills"),
    ("SkilLab has over 2,000 skills.", "over 2,000 skills"),
    ("The sentinel tier has 99 skills.", "sentinel tier has 99 skills"),
    ("There are 20 healers.", "20 healers"),
    ("The router has 45 MCP tools.", "45 MCP tools"),
    ("The cold-email skill is in the coding tier.", "cold-email is in coding"),
    ("cold-email (handy/finance) wrote this skill reply.", "cold-email is in handy/finance"),
    ("The cold-email skill is version 9.9.9.", "cold-email 9.9.9"),
    ("Call the router's `launch_rocket` tool.", "launch_rocket"),
    ("Run `skillab-router teleport` next.", "skillab-router teleport"),
    ("Run `skillab-router route --warp 'hi'` next.", "skillab-router route --warp"),
    ("See https://github.com/spiderth0n/SkilLab-Unicorn for more.", "https://github.com/spiderth0n/SkilLab-Unicorn"),
    ("skillab-router v99.0.0 is out.", "skillab-router 99.0.0"),
    ("The cold-email skill does not exist.", "cold-email"),
])
def test_wrong_claims_are_flagged(cat, text, claim):
    rep = guarding.check_text(cat, text)
    assert rep["verdict"] == "flag", rep
    assert claim in by_status(rep, "conflict"), rep["claims"]


# ------------------------------------------------------------------ true negatives
def test_correct_claims_pass(cat):
    c = cat.counts()
    t = c["by_tier"]
    s = cat.by_id["cold-email"]
    text = (f"I used the cold-email skill from the handy tier. The SkilLab library has {c['total']:,} skills: handy {t['handy']}, "
            f"coding {t['coding']}, architecture {t['architecture']}, sentinel {t['sentinel']}.\n"
            f"There are {len(cat.healers())} healers. The router has {len(TOOLS)} MCP tools, such as the `route_request` tool.\n"
            f"The cold-email skill is version {s.version}. Run `skillab-router route --guard 'hi'`. skillab-router v{__version__}.\n"
            f"Source: https://github.com/spiderth0n/SkilLab-SKILLS/tree/main/{s.path}")
    rep = guarding.check_text(cat, text)
    assert rep["verdict"] == "pass" and rep["counts"]["conflict"] == rep["counts"]["unverified"] == 0, rep["claims"]
    assert {x["type"] for x in rep["claims"]} == {"skill", "tier", "count", "tool", "command", "version", "link"}
    assert rep["counts"]["verified"] >= 13


@pytest.mark.parametrize("text", [
    "Strong problem-solving skills matter. Communication is a must-have skill.",
    "I found 3 skills in the catalog that match, and you need 5 coding skills for this job.",
    "Handy 400 ms, coding 800 ms. The score was coding: 8, design: 7.",
    "There is no skill named quantum-invoice-wizard in the catalog.",
    "Let us create a new skill called `my-new-helper`.",
    "Use Slack's `send_message` tool, then run `git status`.",
    "SkilLab has over 1,300 skills.",
    "When to Use This Skill: before you ship. Backend and APIs skill notes.",
    "The fake-seo-tool skill does not exist, but cold-email is in the handy tier.",
    "",
])
def test_ordinary_text_is_not_flagged(cat, text):
    rep = guarding.check_text(cat, text)
    assert rep["verdict"] == "pass", rep["claims"]


def test_every_real_skill_reference_passes(cat):
    f = guarding.facts(cat)
    for s in cat.skills:
        rep = hg.check(f"I used the `{s.id}` skill ({s.tier}/{s.category}).", f)
        assert not by_status(rep, "conflict"), (s.id, rep["claims"])


def test_unverified_strict_ignore_known_facts_and_no_catalog(cat, monkeypatch):
    text = "More at https://example.com/post."
    assert by_status(guarding.check_text(cat, text), "unverified") == ["https://example.com/post"]
    assert guarding.check_text(cat, text, strict=True)["verdict"] == "flag"
    hg.config_path().write_text(json.dumps({"ignore": ["my-draft-skill"], "facts": {"upload limit": "10 MB"}}), encoding="utf-8")
    assert guarding.check_text(cat, "Ran the `my-draft-skill` skill.")["claims"] == []
    assert guarding.check_text(cat, "The upload limit is 10 MB.")["counts"]["verified"] == 1
    assert guarding.check_text(cat, "The upload limit is 50 MB.")["verdict"] == "flag"
    monkeypatch.setenv("SKILLAB_HALLUCINATION_GUARD_STRICT", "on")
    assert guarding.check_text(cat, text)["verdict"] == "flag"
    rep = hg.check("Ran the `cold-email` skill.", hg.make_facts({}))
    assert rep["counts"] == {"verified": 0, "unverified": 1, "conflict": 0}


def test_deterministic(cat):
    text = "Routed to the quantum-invoice-wizard skill. The library has 900 skills."
    assert guarding.check_text(cat, text) == guarding.check_text(cat, text)


# ------------------------------------------------------------------ Router integration
def make_router(reply=None):
    r = Router(RouterConfig())
    if reply:
        orig = r.executor.execute

        def execute(call):
            att = orig(call)
            att.output = {**(att.output or {}), "response": reply}
            return att

        r.executor.execute = execute
    return r


def test_off_by_default():
    res = make_router("I used the quantum-invoice-wizard skill.").route(REQ)
    assert res.hallucination_guard is None and "hallucination_guard" not in res.to_dict()
    assert not any("Guard" in n for n in res.notes)


def test_flags_after_output_without_changing_it(monkeypatch):
    bad = "I used the quantum-invoice-wizard skill. The library has 900 skills."
    base = make_router(bad).route(REQ)
    res = make_router(bad).route(REQ, guard=True)
    assert res.hallucination_guard["verdict"] == "flag"
    assert {"quantum-invoice-wizard", "900 skills"} <= set(by_status(res.hallucination_guard, "conflict"))
    assert (res.display, res.output, res.status) == (base.display, base.output, base.status)
    assert any("Hallucination Guard flagged 2 claims" in n for n in res.notes) and res.speech.startswith("Careful, 2 claims")
    monkeypatch.setenv("SKILLAB_HALLUCINATION_GUARD", "on")
    assert make_router(bad).route(REQ).hallucination_guard["verdict"] == "flag"
    assert make_router(bad).route(REQ, guard=False).hallucination_guard is None  # the per-request option wins


def test_good_route_passes():
    res = make_router().route(REQ, guard=True)
    assert res.hallucination_guard["verdict"] == "pass" and res.notes == []
    assert "routed to cold-email (handy)" in by_status(res.hallucination_guard, "verified")


def test_wrong_routing_card_is_flagged():
    r = make_router()
    res = r.route(REQ)
    res.skill = {**res.skill, "tier": "coding"}
    assert guarding.review(r.catalog, res).hallucination_guard["verdict"] == "flag"
    res = r.route(REQ)
    res.candidates = [{"id": "made-up-skill", "tier": "handy"}]
    assert guarding.review(r.catalog, res).hallucination_guard["verdict"] == "flag"


def test_guard_error_is_reported_not_passed(monkeypatch):
    monkeypatch.setattr(guarding, "check_text", lambda *a, **k: 1 / 0)
    res = make_router().route(REQ, guard=True)
    assert res.status == "ok" and res.hallucination_guard["verdict"] == "error"


def test_per_request_choice_covers_a_pending_question():
    r = make_router()
    first = r.route("write a sql query", guard=True, session_id="s1")
    if first.status != "needs_input":
        first.status = "needs_input"
        r._guard_result(first, True)
    assert r.sessions.get("s1").prefs["guard"] is True
    r._resume = lambda sid, answer: make_router().route(REQ, session_id="s1")
    assert r.resume("s1", "1").hallucination_guard is not None
    assert r.sessions.get("s1").prefs["guard"] is None


# ------------------------------------------------------------------ CLI, HTTP, MCP entries
def test_cli():
    from typer.testing import CliRunner

    from skillab_router.cli import app

    run = CliRunner()
    res = run.invoke(app, ["hallucination-guard", "Routed to the quantum-invoice-wizard skill.", "--fail-on-flag"])
    assert res.exit_code == 1 and json.loads(res.output)["verdict"] == "flag"
    res = run.invoke(app, ["hallucination-guard", "I used the cold-email skill."])
    assert res.exit_code == 0 and json.loads(res.output)["verdict"] == "pass"
    res = run.invoke(app, ["route", REQ, "--guard", "--json"])
    assert json.loads(res.output)["hallucination_guard"]["verdict"] == "pass"


def test_http():
    from fastapi.testclient import TestClient

    from skillab_router.api import create_app

    c = TestClient(create_app(make_router()))
    assert c.post("/v1/hallucination-guard", json={"text": "The library has 900 skills."}).json()["verdict"] == "flag"
    assert c.get("/v1/hallucination-guard/config").json()["enabled"] is False
    assert c.post("/v1/route", json={"request": REQ, "guard": True}).json()["hallucination_guard"]["verdict"] == "pass"
    assert "hallucination_guard" not in c.post("/v1/route", json={"request": REQ}).json()


def test_mcp():
    srv = Server(make_router())
    assert "hallucination_guard" in {t["name"] for t in TOOLS} and len(TOOLS) == 23
    assert srv.call("hallucination_guard", {"text": "The library has 900 skills."})["verdict"] == "flag"
    assert srv.call("route_request", {"request": REQ, "guard": True})["hallucination_guard"]["verdict"] == "pass"
