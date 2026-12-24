"""The four watching Sentinels, at work inside the Router: Rate-limit Guardian, PII Scrubber, Cost Sentinel, Drift Detector."""
from __future__ import annotations

import json
import re

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from skillab_router import Router, RouterConfig, auditlog, runtimes, watching
from skillab_router.api import create_app
from skillab_router.cli import app
from skillab_router.cost_sentinel import review
from skillab_router.drift_detector import detect
from skillab_router.mcp_server import TOOLS, Server
from skillab_router.pii_scrubber import scrub
from skillab_router.providers import FakeProvider
from skillab_router.providers.base import Capabilities
from skillab_router.rate_limit_guardian import evaluate

ASK = "Write a cold email to Ana, ana.ruiz@example.com, +1 555-201-7788."
PRICES = {"cloud-1": {"in": 1.0, "out": 2.0}}


class Cloud(FakeProvider):
    """The fake model, made to look like a paid provider somewhere else: external, and it reports token counts."""

    name = "cloud"
    capabilities = Capabilities(json_mode=True)

    def __init__(self, usage=(100, 50)):
        super().__init__()
        self.model, self.usage, self.seen = "cloud-1", usage, []

    def complete(self, messages, max_tokens=1200, json_mode=False):
        self.seen.append(messages)
        comp = super().complete(messages, max_tokens, json_mode)
        comp.usage = {"prompt_tokens": self.usage[0], "completion_tokens": self.usage[1]} if self.usage else {}
        return comp


@pytest.fixture(autouse=True)
def clean(monkeypatch, tmp_path):
    for v in ("SKILLAB_SESSION_QUOTA", "SKILLAB_COST_SENTINEL", "SKILLAB_PII_SCRUBBER"):
        monkeypatch.delenv(v, raising=False)
    monkeypatch.setenv("SKILLAB_WATCH_CONFIG", str(tmp_path / "watch.json"))
    monkeypatch.setenv("SKILLAB_AUDIT_LOG_DIR", str(tmp_path / "audit"))
    monkeypatch.setenv("SKILLAB_AUDIT_LOG", "on")


@pytest.fixture(params=["builtin", "langgraph"])
def engine(request):
    if request.param == "langgraph":
        pytest.importorskip("langgraph")
    return request.param


def make(provider=None, engine="builtin"):
    r = Router(RouterConfig(engine=engine), provider=provider or Cloud())
    r.waits = []
    r.sleeper = r.waits.append
    return r


def go(r, sid=None, request=ASK, **kw):
    return r.route(request, session_id=sid, skill="cold-email", clarify=False, **kw)


def configure(tmp_path, **settings):
    (tmp_path / "watch.json").write_text(json.dumps(settings), encoding="utf-8")


def log(event="skill_execution"):
    return [e["details"] for e in auditlog.query(event=event)]


# ------------------------------------------------------------------ PII Scrubber

def test_personal_data_reaches_neither_the_provider_nor_the_log(engine):
    r = make(engine=engine)
    res = go(r)
    sent = json.dumps(r.provider.seen)
    assert "ana.ruiz" not in sent and "555-201" not in sent and "[EMAIL_1]" in sent and "[PHONE_1]" in sent
    assert "ana.ruiz@example.com" in json.dumps(res.output)       # put back in the reply, on this computer
    written = "".join(p.read_text(encoding="utf-8") for p in auditlog.log_dir().glob("*.jsonl"))
    assert "ana.ruiz" not in written and "555-201" not in written and "[EMAIL_1]" in written
    assert auditlog.verify()["ok"]


def test_a_sandbox_gets_the_scrubbed_prompt_too():
    r = make()
    go(r, runtime="fake")
    assert "ana.ruiz" not in json.dumps(runtimes.get_runtime("fake").runs[-1]["messages"])


def test_a_model_on_this_computer_gets_the_text_as_it_is():
    r = make(FakeProvider())
    go(r)
    assert "ana.ruiz@example.com" in json.dumps(r.provider.calls)


@pytest.mark.parametrize("config, external", [({"base_url": "http://localhost:11434"}, False), ({"host": "127.0.0.1:11434"}, False),
                                              ({"base_url": "https://api.example.com/v1"}, True), ({"host": "http://10.0.0.5:11434"}, True)])
def test_a_local_provider_at_another_address_is_external(config, external):
    class P:
        capabilities = Capabilities(local=True)
    P.config = config
    assert watching.is_external(P()) is external


def test_off_is_explicit_and_a_broken_config_still_scrubs_the_log(monkeypatch, tmp_path):
    monkeypatch.setenv("SKILLAB_PII_SCRUBBER", "off")
    r = make()
    go(r)
    assert "ana.ruiz@example.com" in json.dumps(r.provider.seen)
    monkeypatch.delenv("SKILLAB_PII_SCRUBBER")
    (tmp_path / "watch.json").write_text("{broken", encoding="utf-8")
    assert watching.scrub_for_log({"a": "ana@example.com"}) == {"a": "[EMAIL_1]"}


def test_configured_names_are_scrubbed(tmp_path):
    configure(tmp_path, names=["Ana"])
    r = make()
    go(r)
    assert "[NAME_1]" in json.dumps(r.provider.seen) and not re.search(r"\bAna\b", r.provider.seen[0][1]["content"])


# ------------------------------------------------------------------ Rate-limit Guardian

def test_the_session_slows_down_and_then_stops(engine, monkeypatch):
    monkeypatch.setenv("SKILLAB_SESSION_QUOTA", "1000")
    r = make(engine=engine)
    seen = []
    for _ in range(8):
        res = go(r, "s1")
        seen.append(res.rate_limit["verdict"])
        if res.status == "blocked":
            break
    assert seen == ["allow"] * 6 + ["stop"]                     # 6 x 150 = 900 used, and another 150 would not fit
    assert res.rate_limit["used"] == 900 and len(r.provider.seen) == 6      # the stopped call never reached the model
    assert auditlog.query(event="routing_decision")[-1]["outcome"] == "blocked" and len(log()) == 6
    assert go(r, "s2").status in ("ok", "healed")               # another session has its own count


def test_throttling_waits_through_p_delays_sleeper(monkeypatch):
    monkeypatch.setenv("SKILLAB_SESSION_QUOTA", "1100")
    r = make()
    for _ in range(7):
        res = go(r, "s1")
    assert res.rate_limit["verdict"] == "throttle" and r.waits == [res.rate_limit["delay_ms"] / 1000]
    assert res.status in ("ok", "healed") and any("Slowing down" in n for n in res.notes)


def test_a_call_without_a_count_is_said_to_be_unmeasured(monkeypatch):
    monkeypatch.setenv("SKILLAB_SESSION_QUOTA", "1000")
    r = make(Cloud(usage=None))
    go(r, "s1")
    res = go(r, "s1")
    assert res.rate_limit["used"] == 0 and res.rate_limit["unmeasured_calls"] == 1 and "no token count" in res.rate_limit["summary"]
    assert log()[-1]["unmeasured_calls"] == 1 and log()[-1]["usage_in"] is None


def test_without_a_quota_nothing_changes():
    res = go(make())
    assert "rate_limit" not in res.to_dict() and "cost" not in res.to_dict()


def test_a_bad_quota_is_an_error(monkeypatch):
    for bad in ("-5", "lots", "nan"):
        monkeypatch.setenv("SKILLAB_SESSION_QUOTA", bad)
        with pytest.raises(ValueError):
            watching.load_config()


# ------------------------------------------------------------------ Cost Sentinel

def test_an_expensive_request_is_alerted_from_measured_tokens(monkeypatch, tmp_path):
    configure(tmp_path, cost=True, prices=PRICES)
    r = make()
    first = go(r)
    assert first.cost["verdict"] == "not_enough_data" and not first.cost["alerts"]
    for _ in range(4):
        go(r)
    assert go(r).cost["verdict"] == "normal"
    r.provider.inner.usage = (1000, 500)
    res = go(r)
    a = res.cost["alerts"][0]
    assert a["value"] == pytest.approx((1000 * 1 + 500 * 2) / 1e6) and a["usual"] == pytest.approx(200 / 1e6) and a["times"] == 10
    assert a["skill"] == "cold-email" and any(n.startswith("Cost Sentinel") for n in res.notes)
    assert res.cost["total_spend"] == pytest.approx((6 * 200 + 2000) / 1e6)


def test_no_price_means_no_cost(monkeypatch):
    monkeypatch.setenv("SKILLAB_COST_SENTINEL", "on")
    res = go(make())
    assert res.cost["verdict"] == "unpriced" and res.cost["total_spend"] is None and res.cost["unpriced_models"] == ["cloud-1"]


@pytest.mark.parametrize("usage, want", [({"prompt_tokens": 5, "completion_tokens": 2}, {"in": 5, "out": 2}), ({"input_tokens": 5, "output_tokens": 2}, {"in": 5, "out": 2}),
                                         ({"promptTokenCount": 5, "candidatesTokenCount": 2, "thoughtsTokenCount": 3}, {"in": 5, "out": 5}),
                                         ({"prompt_tokens": 5}, None), ({}, None), (None, None), ({"prompt_tokens": None, "completion_tokens": 2}, None)])
def test_usage_is_read_and_never_filled_in(usage, want):
    assert watching.measured(usage) == want


# ------------------------------------------------------------------ nothing is made up

def numbers(text):
    return {float(n.replace(",", "")) for n in re.findall(r"(?<![\w-])\d[\d,]*(?:\.\d+)?", text)}


def test_every_number_in_a_quota_report_was_measured_or_set():
    rep = evaluate([1200, None, 2300], 5000)
    assert numbers(rep["summary"]) <= {3500, 5000, 70, 1500, 2300, 1}
    assert evaluate([700])["verdict"] == "not_judged" and evaluate([700])["quota"] is None


def test_every_number_in_a_cost_report_comes_from_the_records():
    recs = [{"skill": "a", "request": f"r{i}", "cost": 0.5} for i in range(5)] + [{"skill": "a", "request": "r5", "cost": 4.0}]
    rep = review(recs)
    assert numbers(rep["summary"]) <= {1, 3, 4, 0.5} and rep["total_spend"] == 6.5
    empty = review([{"skill": "a", "model": "m"}])
    assert empty["total_spend"] is None and empty["skills"][0]["tokens"] is None and empty["skills"][0]["unmeasured"] == 1


def test_drift_uses_only_measured_weeks():
    runs = [{"skill": "a", "tier": "handy", "date": f"2026-12-{d:02d}", "score": s} for d, s in ((1, 79), (15, 60))]
    rep = detect({"a": 80}, runs, tolerance=15)
    s = rep["skills"][0]
    assert rep["verdict"] == "drifting" and [w["week"] for w in s["weeks"]] == ["2026-W49", "2026-W51"] and s["healer"] == "drift-healer-handy"
    assert numbers(rep["summary"]) <= {60, 20, 80, 15, 2026}     # 2026 is the year of the measured week
    assert detect({"a": 80}, runs[1:], tolerance=15)["verdict"] == "not_enough_data"
    assert detect(None, runs, tolerance=15)["skills"][0]["baseline"] is None
    assert detect({"a": 80}, runs)["verdict"] == "not_enough_data"      # no tolerance was set either


def test_drift_leaves_out_another_model():
    base = {"skills": {"a": 80}, "threshold": {"regression_tolerance": 15}, "model": {"model": "m1"}}
    runs = [{"date": "2026-12-01", "model": {"model": "m1"}, "skills": [{"skill": "a", "score": 79}]},
            {"date": "2026-12-15", "model": {"model": "m2"}, "skills": [{"skill": "a", "score": 10}]}]
    s = detect(base, runs)["skills"][0]
    assert s["status"] == "not_enough_data" and s["left_out_other_model"] == 1


def test_a_scrub_report_never_shows_the_values():
    rep = scrub(ASK + " Card 4111 1111 1111 1111, token=abcdef123456", ["Ana"])
    rest = json.dumps(rep)
    assert not any(v in rest for v in ("ana.ruiz", "555-201", "4111", "abcdef123456", "Ana"))
    same = "The report is ready on 2026-12-24 11:59:59 for order 8812, build 1.2.3, tokens 1200 900 2400."
    assert scrub(same)["clean_text"] == same and scrub(same)["verdict"] == "clean"


# ------------------------------------------------------------------ the doors

CASES = {"rate-limit-guardian": ({"calls": [900, 150], "quota": 1000}, "stop"), "pii-scrubber": ({"text": ASK}, "scrubbed"),
         "drift-detector": ({"runs": [{"skill": "a", "date": "2026-12-01", "score": 70}, {"skill": "a", "date": "2026-12-15", "score": 70}],
                             "baseline": {"a": 72}, "tolerance": 5}, "steady"),
         "cost-sentinel": ({"records": [{"skill": "a", "model": "m", "tokens_in": 5, "tokens_out": 5}]}, "unpriced")}


@pytest.mark.parametrize("name", CASES)
def test_cli_http_and_mcp_agree(name, tmp_path):
    body, verdict = CASES[name]
    r = make()
    f = tmp_path / "in.json"
    f.write_text(json.dumps(body.get("calls") or body.get("records") or body.get("baseline") or ""), encoding="utf-8")
    runs = []
    for i, row in enumerate(body.get("runs", [])):
        (tmp_path / f"run{i}.json").write_text(json.dumps(row), encoding="utf-8")
        runs.append(str(tmp_path / f"run{i}.json"))
    args = {"rate-limit-guardian": ["--file", str(f), "--quota", "1000"], "pii-scrubber": [ASK], "drift-detector": [*runs, "--baseline", str(f), "--tolerance", "5"],
            "cost-sentinel": [str(f)]}[name]
    cli = json.loads(CliRunner().invoke(app, [name, *args]).output)
    http = TestClient(create_app(r)).post(f"/v1/{name}", json=body).json()
    mcp = Server(r).call(name.replace("-", "_"), body)
    assert cli == http == mcp and mcp["verdict"] == verdict and mcp["next_options"]
    assert name.replace("-", "_") in {t["name"] for t in TOOLS} and len(TOOLS) == 28


def test_a_live_session_can_be_checked(monkeypatch):
    monkeypatch.setenv("SKILLAB_SESSION_QUOTA", "1000")
    r = make()
    go(r, "s1")
    client = TestClient(create_app(r))
    assert client.post("/v1/rate-limit-guardian", json={"session_id": "s1"}).json()["used"] == 150
    assert client.post("/v1/rate-limit-guardian", json={"session_id": "nope"}).status_code == 422
    assert client.post("/v1/cost-sentinel", json={"records": [{"cost": -1}]}).status_code == 422


# ------------------------------------------------------------------ asked for in words

ASKED = {
    "rate-limit-guardian": [
        "use rate-limit guardian on this session",
        "is this session near its token quota",
        "I need help with keeping this session under its token quota.",
        "Can you do a Rate-limit Guardian (Slow Down Before The Quota Runs Out) for me?",
        "Throttle this session before the quota runs out.",
        "How much of the session token budget is used? Slow down if it is close.",
    ],
    "pii-scrubber": [
        "run pii scrubber on this text",
        "scrub the personal data from this text",
        "I need help with removing personal data from this message.",
        "Can you do a PII Scrubber (Personal Data Out Before Logs And Providers) for me?",
        "Scrub the emails and phone numbers before this goes to the log.",
        "Mask the personal details in this transcript before we send it to a model provider.",
    ],
    "drift-detector": [
        "run drift detector",
        "has this skill drifted from its QG baseline over the last weeks",
        "I need help with checking whether a skill has drifted from its QG baseline.",
        "Is this skill getting worse week by week compared with its baseline?",
        "Compare the weekly QG scores with the baseline and flag drift.",
    ],
    "cost-sentinel": [
        "run cost sentinel",
        "track spend per skill and alert me on a cost anomaly",
        "I need help with tracking what each skill costs.",
        "Can you do a Cost Sentinel (Spend Per Skill And Per Request) for me?",
        "Which request cost far more than usual for this skill?",
        "Alert me when the spend per request on a skill jumps.",
    ],
}


@pytest.mark.parametrize("want, text", [(k, t) for k, ts in ASKED.items() for t in ts])
def test_asking_in_words_reaches_the_right_one(want, text):
    assert make().route(text).to_dict()["skill"]["id"] == want


@pytest.mark.parametrize("text", ["write a python function that redacts PII", "cut our AWS costs", "plan my marketing budget",
                                  "write a cold email to a client"])
def test_neighbouring_requests_go_elsewhere(text):
    assert ((make().route(text).to_dict().get("skill") or {}).get("id")) not in ASKED
