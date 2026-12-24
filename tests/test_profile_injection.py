"""The reviewed style-twin profile goes into a sandbox with the skill call, and Hallucination Fix is reachable everywhere."""

import json

import pytest

from skillab_router import runtimes
from skillab_router.config import RouterConfig
from skillab_router.mcp_server import TOOLS, Server
from skillab_router.router import Router
from skillab_router.styletwin import REVIEW, SAMPLE_CANDIDATES, SAMPLE_PROFILE, SAMPLE_VECTOR

REQ = "Create an incident postmortem"
SEED = {"style_profile": {**SAMPLE_PROFILE, "profile_id": "sp-raid"}, "proficiency_vector": SAMPLE_VECTOR, "candidates": SAMPLE_CANDIDATES,
        "personal_keywords": ["ledger", "TBC"]}


@pytest.fixture
def box(tmp_path, monkeypatch):
    monkeypatch.setenv("SKILLAB_STYLETWIN_STATE", str(tmp_path / "review.json"))
    fake = runtimes.FakeRuntime()
    runtimes.register_runtime("fake", lambda: fake)
    REVIEW.reset()
    yield fake
    REVIEW.reset()
    runtimes.register_runtime("fake", runtimes.FakeRuntime)


def route(**kw):
    return Router(RouterConfig(provider="fake", persist_sessions=False)).route(REQ, clarify=False, runtime="fake", **kw)


def test_only_a_reviewed_profile_goes_in(box):
    route()
    REVIEW.load_profile(SEED)
    route()
    assert [r["profile"] for r in box.runs] == [None] * len(box.runs)        # sample, then unreviewed
    REVIEW.review(confirm=True)
    route()
    inside = box.runs[-1]["profile"]
    assert inside["style_profile"]["profile_id"] == "sp-raid" and inside["personal_keywords"] == ["ledger", "TBC"]
    REVIEW.review(runtime_policy="off")
    route()
    assert box.runs[-1]["profile"] is None


def test_a_runtime_that_takes_no_profile_still_works(box):
    class Old:
        def complete(self, provider, messages, max_tokens=1200, json_mode=False):
            return provider.complete(messages, max_tokens=max_tokens, json_mode=json_mode)

    runtimes.register_runtime("fake", Old)
    REVIEW.load_profile(SEED)
    REVIEW.review(confirm=True)
    assert route().status in ("ok", "healed")


def test_the_prompt_changes_only_with_auto_apply_and_an_accepted_skill(box):
    REVIEW.load_profile(SEED)
    system = lambda: box.runs[-1]["messages"][0]["content"]  # noqa: E731
    REVIEW.review(accepted=["commit-craft"])
    route(skill="commit-craft")
    assert "USER STYLE" not in system()
    REVIEW.review(runtime_policy="auto-apply-in-scope")
    route(skill="commit-craft")
    assert "USER STYLE" in system() and "snake_case" in system()
    route(skill="cold-email")
    assert "USER STYLE" not in system()


def test_keywords_survive_a_restart_and_are_checked(box):
    from skillab_router.styletwin import StyleTwinReview

    REVIEW.load_profile(SEED)
    assert StyleTwinReview().keywords == ["ledger", "TBC"] == REVIEW.dashboard()["personal_keywords"]
    for bad in ("ledger", ["x"] * 41, [1], [""]):
        with pytest.raises(ValueError):
            REVIEW.load_profile({**SEED, "personal_keywords": bad})


RECORD = {"answers": [{"id": "a1", "text": "I keep a paper ledger."}], "questions": [{"id": "q1", "text": "How do you set up your Excel sheets?"}],
          "seed": {"personal_keywords": ["ledger", "Salesforce"]}}


def test_hallucination_fix_over_cli_http_and_mcp(tmp_path):
    from fastapi.testclient import TestClient
    from typer.testing import CliRunner

    from skillab_router.api import create_app
    from skillab_router.cli import app

    r = Router(RouterConfig(provider="fake", persist_sessions=False))
    f = tmp_path / "rec.json"
    f.write_text(json.dumps(RECORD), encoding="utf-8")
    res = CliRunner().invoke(app, ["hallucination-fix", str(f)])
    assert res.exit_code == 1
    assert "hallucination_fix" in {t["name"] for t in TOOLS} and len(TOOLS) == 24
    for rep in (json.loads(res.output), TestClient(create_app(r)).post("/v1/hallucination-fix", json=RECORD).json(),
                Server(r).call("hallucination_fix", {"record": RECORD})):
        assert rep["verdict"] == "quarantined" and rep["questions"] == [] and rep["seed"]["personal_keywords"] == ["ledger"]


def test_hallucination_fix_takes_plain_sentences(tmp_path):
    from typer.testing import CliRunner

    from skillab_router.cli import app

    f = tmp_path / "r.json"
    f.write_text(json.dumps({"answers": ["I keep a ledger."], "questions": ["Do you like your ledger?"], "seed": {"personal_keywords": ["ledger", "Salesforce"]}}))
    res = CliRunner().invoke(app, ["hallucination-fix", str(f)])
    assert json.loads(res.output)["seed"]["personal_keywords"] == ["ledger"]
    f.write_text("[1]")
    assert CliRunner().invoke(app, ["hallucination-fix", str(f)]).exit_code == 2
