"""Style-twin blockers: loading a real modulator profile, saved review state, MCP/HTTP/CLI loading."""

from __future__ import annotations

import copy
import json
import os
import subprocess
import sys

import pytest
from fastapi.testclient import TestClient

from skillab_router import auditlog
from skillab_router.api import create_app
from skillab_router.mcp_server import Server
from skillab_router.styletwin import REVIEW, SAMPLE_CANDIDATES, SAMPLE_PROFILE, SAMPLE_VECTOR, state_path


@pytest.fixture(autouse=True)
def _fresh(monkeypatch, tmp_path):
    monkeypatch.setenv("SKILLAB_AUDIT_LOG_DIR", str(tmp_path / "audit"))
    monkeypatch.setenv("SKILLAB_STYLETWIN_STATE", str(tmp_path / "state" / "review.json"))
    monkeypatch.delenv("SKILLAB_AUDIT_LOG", raising=False)
    REVIEW.reset()
    yield
    REVIEW.reset()


def modulator_output(pid="sp-real00001"):
    prof = copy.deepcopy(SAMPLE_PROFILE)
    prof["profile_id"] = pid
    return {"status": "skeleton", "style_profile": prof, "proficiency_vector": copy.deepcopy(SAMPLE_VECTOR),
            "candidates": copy.deepcopy(SAMPLE_CANDIDATES), "consent_ids": ["c0ffee000001"]}


def test_dashboard_falls_back_to_sample_and_says_so():
    d = TestClient(create_app()).get("/v1/style-twin/dashboard").json()
    assert d["profile_source"] == "sample" and d["profile_id"] == "sp-sample0001"
    assert "sample" in d["profile_note"]


def test_http_loads_real_profile_and_package_carries_its_id():
    c = TestClient(create_app())
    d = c.post("/v1/style-twin/profile", json=modulator_output()).json()
    assert d["profile_source"] == "loaded" and d["profile_id"] == "sp-real00001"
    assert c.get("/v1/style-twin/dashboard").json()["profile_id"] == "sp-real00001"
    c.post("/v1/style-twin/review", json={"accepted": ["commit-craft"]})
    p = c.post("/v1/style-twin/package", json={"delay_ms": 800}).json()
    assert p["requested"] and p["profile_id"] == "sp-real00001"
    assert p["style_profile"]["profile_id"] == "sp-real00001"
    loads = [e for e in auditlog.entries() if (e.get("details") or {}).get("step") == "dashboard_load"]
    assert loads and loads[-1]["details"]["profile_id"] == "sp-real00001"


def test_review_body_can_carry_profile_wrapped():
    c = TestClient(create_app())
    d = c.post("/v1/style-twin/review", json={"profile": modulator_output("sp-wrapped01"), "confirm": True}).json()
    assert d["profile_id"] == "sp-wrapped01" and d["review_status"] == "confirmed"


@pytest.mark.parametrize("bad", [
    {}, {"style_profile": {}},
    {**modulator_output(), "candidates": "none"},
    {**modulator_output(), "proficiency_vector": {"scores": {}, "confidence": {}, "prompting_level": "advanced"}},
    "not an object",
])
def test_malformed_profile_rejected(bad):
    c = TestClient(create_app())
    body = bad if isinstance(bad, dict) else {"profile": bad}
    assert c.post("/v1/style-twin/profile", json=body).status_code in (400, 422)
    assert c.get("/v1/style-twin/dashboard").json()["profile_source"] == "sample"


def test_malformed_trait_rejected():
    bad = modulator_output()
    bad["style_profile"]["traits"][0]["confidence"] = 7
    c = TestClient(create_app())
    r = c.post("/v1/style-twin/profile", json={"profile": bad})
    assert r.status_code == 400 and "confidence" in r.json()["detail"]


def test_mcp_profile_argument():
    s = Server()
    d = s.call("style_twin_dashboard", {"profile": modulator_output("sp-mcp000001")})
    assert d["profile_source"] == "loaded" and d["profile_id"] == "sp-mcp000001"
    assert s.call("style_twin_review", {"profile": {"bad": 1}})["loaded"] is False


def test_cli_profile_option(tmp_path):
    f = tmp_path / "profile.json"
    f.write_text(json.dumps(modulator_output("sp-cli000001")))
    env = {**os.environ, "PYTHONPATH": "src"}
    out = subprocess.run([sys.executable, "-m", "skillab_router.cli", "style-twin", "load", "--profile", str(f)],
                         capture_output=True, text=True, env=env, cwd=os.path.dirname(os.path.dirname(__file__)))
    assert out.returncode == 0, out.stderr
    assert "loaded modulator profile sp-cli000001" in out.stdout
    bad = tmp_path / "bad.json"
    bad.write_text("{}")
    out = subprocess.run([sys.executable, "-m", "skillab_router.cli", "style-twin", "load", "--profile", str(bad)],
                         capture_output=True, text=True, env=env, cwd=os.path.dirname(os.path.dirname(__file__)))
    assert out.returncode == 2 and "malformed" in (out.stdout + out.stderr)


def test_review_state_survives_restart_and_reset_clears():
    c = TestClient(create_app())
    c.post("/v1/style-twin/profile", json=modulator_output("sp-restart01"))
    c.post("/v1/style-twin/review", json={"accepted": ["tidy-comments"], "trait_edits": {"comments": "few-comments"}})
    assert state_path().is_file()
    # a restart: a new process / new review object reads the saved file
    code = ("from skillab_router.styletwin import StyleTwinReview as S; import json; d = S().dashboard();"
            "print(json.dumps([d['profile_source'], d['profile_id'], d['review_status'],"
            "[x['skill_id'] for x in d['ranked_skills'] if x['accepted']],"
            "{t['kind']: t['value'] for t in d['style_profile']['traits']}['comments']]))")
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                         env={**os.environ, "PYTHONPATH": "src"}, cwd=os.path.dirname(os.path.dirname(__file__)))
    assert json.loads(out.stdout) == ["loaded", "sp-restart01", "edited", ["tidy-comments"], "few-comments"], out.stderr
    c2 = TestClient(create_app())
    assert c2.get("/v1/style-twin/dashboard").json()["review_status"] == "edited"
    REVIEW.reset()
    assert not state_path().exists()
    assert REVIEW.dashboard()["profile_source"] == "sample"


def test_saved_state_is_redacted_and_atomic(tmp_path):
    REVIEW.load_profile(modulator_output())
    REVIEW.review(trait_edits={"naming": "token=ghp_" + "a" * 36})
    text = state_path().read_text()
    assert "ghp_" + "a" * 36 not in text
    assert not list(state_path().parent.glob(".review-*"))


def test_state_deleted_elsewhere_falls_back_to_sample():
    REVIEW.load_profile(modulator_output())
    state_path().unlink()   # e.g. consent revoked in the root CLI purged it
    assert REVIEW.dashboard()["profile_source"] == "sample"
