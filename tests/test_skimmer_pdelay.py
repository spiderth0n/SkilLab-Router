"""Skimmer and P-Delay: independent units, their config precedence, and Router integration (alone and chained)."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from skillab_router import Router, RouterConfig, pacing, pdelay, skimmer

SRC = Path(__file__).resolve().parents[1] / "src" / "skillab_router"


@pytest.fixture(autouse=True)
def isolated_config(tmp_path, monkeypatch):
    monkeypatch.setenv("SKILLAB_PDELAY_CONFIG", str(tmp_path / "p-delay.json"))
    monkeypatch.setenv("SKILLAB_SKIMMER_CONFIG", str(tmp_path / "skimmer.json"))
    monkeypatch.setenv("SKILLAB_STYLETWIN_STATE", str(tmp_path / "review.json"))
    for k in ("SKILLAB_PDELAY", "SKILLAB_SKIMMER", "SKILLAB_CHAIN_SKIMMER_PDELAY", "SKILLAB_PDELAY_HANDY_MS",
              "SKILLAB_PDELAY_CODING_MS"):
        monkeypatch.delenv(k, raising=False)


# ------------------------------------------------------------------ independence
def test_modules_do_not_import_each_other():
    pd = (SRC / "pdelay.py").read_text(encoding="utf-8")
    sk = (SRC / "skimmer.py").read_text(encoding="utf-8")
    assert "skimmer" not in pd.lower()
    assert "pdelay" not in sk.lower() and "p-delay" not in sk.lower() and "p_delay" not in sk.lower()


# ------------------------------------------------------------------ Skimmer: keyword preservation
CASES = [
    ("Hi, could you please review my Python function for bugs? Thanks!", "review my Python function for bugs?"),
    ("Please, please fix the bug in parse_csv(), it fails on 'a,b'", "fix the bug in parse_csv(), it fails on 'a,b'"),
    ("I was wondering if you could write a cold email to a new sales lead. Thank you!", "write a cold email to a new sales lead."),
    ("Draft an invoice for Acme, 3 items, total 450 USD", "Draft an invoice for Acme, 3 items, total 450 USD"),
    ("Summarize the meeting notes. Summarize the meeting notes.", "Summarize the meeting notes."),
    ('Can you explain what "please" means in British English?', 'explain what "please" means in British English?'),
    ("Run `git status` and show me the output", "Run `git status` and show me the output"),
    ("Could you help? Thanks!", "help?"),
    ("please", "please"),
    ("Write a Python function that returns the sum of two numbers", "Write a Python function that returns the sum of two numbers"),
    ("मुझे मेरी फ़ाइल पढ़ें", "मुझे मेरी फ़ाइल पढ़ें"),
    ("¿Puedes revisar mi código, por favor?", "¿Puedes revisar mi código, por favor?"),
    ("Compare sales sales figures for Q3 and Q3", "Compare sales sales figures for Q3 and Q3"),
    ("Check src/skillab_router/router.py and snake_case names", "Check src/skillab_router/router.py and snake_case names"),
]


@pytest.mark.parametrize("text,expected", CASES)
def test_skimmer_output(text, expected):
    assert skimmer.skim(text)["skimmed"] == expected


@pytest.mark.parametrize("text,_expected", CASES)
def test_skimmer_keeps_every_content_keyword_in_order_and_adds_nothing(text, _expected):
    res = skimmer.skim(text)
    words_in = [skimmer._norm(w["core"]) for w in skimmer.tokenize(text)]
    words_out = [skimmer._norm(w["core"]) for w in skimmer.tokenize(res["skimmed"])]
    # every output word is a word the user wrote (nothing added or reworded)
    pool = list(words_in)
    for w in words_out:
        assert w in pool, (text, w)
        pool.remove(w)
    # output words appear in the user's order (subsequence)
    it = iter(words_in)
    assert all(w in it for w in words_out), text
    # only filler or repeats were removed
    removed = {skimmer._norm(w) for w in res["removed"]}
    filler = skimmer.FILLER_WORDS | skimmer.EDGE_FILLER | {w for p in skimmer.FILLER_PHRASES for w in p.split()}
    content = [w for w in words_in if w not in filler]
    for w in set(content):
        assert w in words_out or w in removed and content.count(w) > words_out.count(w), (text, w)
    for w in set(content):
        if w not in removed:
            assert words_out.count(w) >= content.count(w), (text, w)


def test_skimmer_is_deterministic():
    text = "Hi, could you please review my Python function for bugs? Thanks!"
    assert all(skimmer.skim(text) == skimmer.skim(text) for _ in range(5))


def test_skimmer_personal_patterns_from_style_twin_profile():
    text = "Please review the please-check flag"
    assert "Please" in skimmer.skim(text)["removed"]
    prof = {"style_profile": {"personal_keywords": ["please"]}}
    res = skimmer.skim(text, prof)
    assert res["skimmed"].startswith("Please review")
    assert "Please" in res["personal_kept"]
    assert skimmer.personal_patterns({"proficiency_vector": {"keyword_patterns": ["please"]}}) == ["please"]
    res2 = skimmer.skim("Kindly list my tasks", personal=["kindly"])
    assert res2["skimmed"] == "Kindly list my tasks"


def test_skimmer_config_opt_in(tmp_path, monkeypatch):
    assert skimmer.load_config()["enabled"] is False
    monkeypatch.setenv("SKILLAB_SKIMMER", "on")
    assert skimmer.load_config()["enabled"] is True
    monkeypatch.setenv("SKILLAB_SKIMMER", "off")
    assert skimmer.load_config()["enabled"] is False


# ------------------------------------------------------------------ P-Delay: config precedence
def write_cfg(data):
    import os

    Path(os.environ["SKILLAB_PDELAY_CONFIG"]).write_text(json.dumps(data), encoding="utf-8")


def test_tier_defaults():
    assert {t: pdelay.resolve(t, enabled=True)["delay_ms"] for t in ("handy", "coding", "architecture", "sentinel")} == {
        "handy": 400, "coding": 800, "architecture": 1500, "sentinel": 1500}
    assert pdelay.resolve("coding", enabled=True)["source"] == "tier_default"


def test_precedence_request_skill_style_tier():
    style = {"proficiency_vector": {"delay_ms": 1200}}
    write_cfg({"enabled": True, "skills": {"invoice-drafting": 650}})
    r = pdelay.resolve("handy", "invoice-drafting", 250, None, style)
    assert (r["delay_ms"], r["source"]) == (250, "request")
    r = pdelay.resolve("handy", "invoice-drafting", None, None, style)
    assert (r["delay_ms"], r["source"]) == (650, "skill")
    r = pdelay.resolve("handy", "other-skill", None, None, style)
    assert (r["delay_ms"], r["source"]) == (1200, "style_twin")
    r = pdelay.resolve("handy", "other-skill", None, None, None)
    assert (r["delay_ms"], r["source"]) == (400, "tier_default")
    r = pdelay.resolve("handy", "invoice-drafting", 0, None, style)
    assert (r["delay_ms"], r["source"]) == (0, "request")  # 0 is a valid per-request value


def test_skill_metadata_override_argument():
    assert pdelay.resolve("coding", "x", None, 90, None, enabled=True)["source"] == "skill"


def test_global_off_and_defaults_off(monkeypatch):
    assert pdelay.resolve("coding")["source"] == "off"  # opt-in: off by default
    write_cfg({"enabled": True})
    assert pdelay.resolve("coding")["delay_ms"] == 800
    monkeypatch.setenv("SKILLAB_PDELAY", "off")
    assert pdelay.resolve("coding", request_ms=500)["delay_ms"] == 0
    assert pdelay.switched_off()


def test_config_file_and_env_change_tier_defaults(monkeypatch):
    write_cfg({"enabled": True, "tiers": {"handy": 100}, "max_delay_ms": 2000})
    assert pdelay.resolve("handy")["delay_ms"] == 100
    monkeypatch.setenv("SKILLAB_PDELAY_HANDY_MS", "150")
    assert pdelay.resolve("handy")["delay_ms"] == 150
    assert pdelay.resolve("handy", request_ms=99999)["delay_ms"] == 2000  # capped


def test_apply_uses_injected_sleeper():
    calls = []
    assert pdelay.apply(250, calls.append) == 250
    pdelay.apply(0, calls.append)
    assert calls == [0.25]


def test_style_twin_delay_from_corpus_timing():
    from skillab_router.styletwin_delay import delay_preference, derive_delay_ms, with_delay_field

    prof = {"style_profile": {"timing": {"pauses_before_complex_ms": [900, 1400, 1100]}}}
    assert derive_delay_ms(prof) == 1100
    assert delay_preference(prof) == {"delay_ms": 1100, "source": "corpus_timing"}
    full = {"style_profile": {}, "proficiency_vector": {}, "timing": {"events": [{"pause_ms": 700, "complex": True}]}}
    assert with_delay_field(full)["proficiency_vector"]["delay_ms"] == 700
    assert derive_delay_ms({"style_profile": {}}) is None


# ------------------------------------------------------------------ Router integration
def make_router():
    r = Router(RouterConfig())
    r.calls = []
    r.sleeper = r.calls.append
    return r


REQ = "Hi, could you please write a cold email to a new sales lead? Thanks!"


def spy_execute(r):
    seen = []
    orig = r.executor.execute

    def wrapped(call):
        seen.append({"slept": list(r.calls), "user": call.user})
        return orig(call)

    r.executor.execute = wrapped
    return seen


def test_default_route_unchanged():
    r = make_router()
    res = r.route(REQ)
    assert res.pacing is None and "pacing" not in res.to_dict()
    assert res.request == REQ and r.calls == []


def test_skimmer_alone_before_execution():
    r = make_router()
    seen = spy_execute(r)
    res = r.route(REQ, skim=True)
    assert res.skill["id"] == "cold-email"  # routing used the original request
    assert res.pacing["order"] == ["skimmer"] and "p_delay" not in res.pacing
    assert res.pacing["skimmer"]["skimmed"] == "write a cold email to a new sales lead?"
    assert "write a cold email to a new sales lead?" in seen[0]["user"]
    assert REQ not in seen[0]["user"]
    assert r.calls == []


def test_pdelay_alone_before_execution():
    r = make_router()
    seen = spy_execute(r)
    res = r.route("Write a cold email to a new sales lead.", pdelay=True)
    assert res.pacing["order"] == ["p_delay"] and "skimmer" not in res.pacing
    assert res.pacing["p_delay"]["delay_ms"] == 400 and res.pacing["p_delay"]["source"] == "tier_default"
    assert seen[0]["slept"] == [0.4]  # the delay happened before the skill ran
    res = r.route("Review my Python function for bugs and fix it.", pdelay=True, skill="python-engineering")
    assert res.pacing["p_delay"]["tier"] == "coding" and res.pacing["p_delay"]["delay_ms"] == 800


def test_request_delay_override_and_off_switch(monkeypatch):
    r = make_router()
    res = r.route("Write a cold email to a new sales lead.", delay_ms=150)
    assert res.pacing["p_delay"]["delay_ms"] == 150 and r.calls == [0.15]
    monkeypatch.setenv("SKILLAB_PDELAY", "off")
    r2 = make_router()
    res = r2.route("Write a cold email to a new sales lead.", delay_ms=150)
    assert res.pacing["p_delay"]["delay_ms"] == 0 and r2.calls == []


def test_style_twin_preference_used_by_router():
    from skillab_router.styletwin import REVIEW, SAMPLE_CANDIDATES, SAMPLE_PROFILE, SAMPLE_VECTOR

    data = {"style_profile": SAMPLE_PROFILE, "proficiency_vector": {**SAMPLE_VECTOR, "delay_ms": 950},
            "candidates": SAMPLE_CANDIDATES}
    REVIEW.load_profile(data)
    try:
        r = make_router()
        res = r.route("Write a cold email to a new sales lead.", pdelay=True)
        assert res.pacing["p_delay"]["delay_ms"] == 950 and res.pacing["p_delay"]["source"] == "style_twin"
    finally:
        REVIEW.reset()


def test_chain_skimmer_then_delay(monkeypatch):
    r = make_router()
    seen = spy_execute(r)
    res = r.route(REQ, chain=True)
    assert res.pacing["chain"] is True and res.pacing["order"] == ["skimmer", "p_delay"]
    assert "write a cold email to a new sales lead?" in seen[0]["user"]
    assert seen[0]["slept"] == [0.4]
    monkeypatch.setenv("SKILLAB_CHAIN_SKIMMER_PDELAY", "1")
    r2 = make_router()
    assert r2.route(REQ).pacing["chain"] is True


def test_plan_flags():
    assert pacing.plan({}) == {"skim": False, "delay": False, "chain": False}
    assert pacing.plan({"delay_ms": 10})["delay"] is True


REGRESSION = [
    ("parse this csv file", "python-engineering"),
    ("Write a cold email to a new sales lead.", "cold-email"),
    ("Draft an invoice for my client", "invoice-drafting"),
]


def test_routing_regression_unchanged_with_skimmer_on(monkeypatch):
    base = make_router()
    monkeypatch.setenv("SKILLAB_SKIMMER", "on")
    monkeypatch.setenv("SKILLAB_CHAIN_SKIMMER_PDELAY", "1")
    on = make_router()
    for text, _ in REGRESSION:
        a, b = base.route(text), on.route(text)
        assert (a.skill or {}).get("id") == (b.skill or {}).get("id"), text
        assert a.status == b.status


# ------------------------------------------------------------------ CLI, HTTP, MCP entries
def test_cli_standalone_commands():
    from typer.testing import CliRunner

    from skillab_router.cli import app

    run = CliRunner()
    res = run.invoke(app, ["skimmer", REQ])
    assert res.exit_code == 0, res.output
    assert json.loads(res.output)["skimmed"] == "write a cold email to a new sales lead?"
    res = run.invoke(app, ["p-delay", "resolve", "--tier", "architecture"])
    assert res.exit_code == 0, res.output
    assert json.loads(res.output)["delay_ms"] == 1500


def test_http_standalone_endpoints():
    from fastapi.testclient import TestClient

    from skillab_router.api import create_app

    r = make_router()
    c = TestClient(create_app(r))
    out = c.post("/v1/skimmer", json={"text": REQ}).json()
    assert out["skimmed"] == "write a cold email to a new sales lead?"
    assert c.post("/v1/p-delay/resolve", json={"tier": "sentinel"}).json()["delay_ms"] == 1500
    d = c.post("/v1/route", json={"request": REQ, "chain": True, "delay_ms": 50}).json()
    assert d["pacing"]["chain"] is True and d["pacing"]["p_delay"]["delay_ms"] == 50
    assert r.calls == [0.05]


def test_mcp_standalone_tools():
    from skillab_router.mcp_server import TOOLS, Server

    names = {t["name"] for t in TOOLS}
    assert {"skimmer", "p_delay"} <= names and len(TOOLS) == 22
    srv = Server(make_router())
    assert srv.call("skimmer", {"text": REQ})["skimmed"] == "write a cold email to a new sales lead?"
    assert srv.call("p_delay", {"tier": "coding"})["delay_ms"] == 800
    d = srv.call("route_request", {"request": REQ, "skim": True})
    assert d["pacing"]["skimmer"]["skimmed"] == "write a cold email to a new sales lead?"
