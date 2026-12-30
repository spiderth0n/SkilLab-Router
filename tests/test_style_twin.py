"""Style-twin dashboard step (skeleton): dashboard, review, package and audit-log events."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from skillab_router import auditlog
from skillab_router.api import create_app
from skillab_router.mcp_server import Server
from skillab_router.styletwin import REVIEW


@pytest.fixture(autouse=True)
def _fresh(monkeypatch, tmp_path):
    monkeypatch.setenv("SKILLAB_AUDIT_LOG_DIR", str(tmp_path / "audit"))
    monkeypatch.delenv("SKILLAB_AUDIT_LOG", raising=False)
    REVIEW.reset()
    yield
    REVIEW.reset()


def test_dashboard_sample():
    c = TestClient(create_app())
    d = c.get("/v1/style-twin/dashboard").json()
    assert d["style_summary"] and d["prompting_level"] in ("beginner", "intermediate", "advanced")
    scores = [s["score"] for s in d["ranked_skills"]]
    assert scores == sorted(scores, reverse=True) and d["next_options"]
    assert c.get("/app/style-twin.html").status_code == 200


def test_review_edit_package_and_audit():
    c = TestClient(create_app())
    assert c.post("/v1/style-twin/package").json()["requested"] is False
    r = c.post("/v1/style-twin/review", json={"accepted": ["commit-craft"], "rejected": ["namekit"],
                                             "trait_edits": {"comments": "few-comments"}}).json()
    assert r["review_status"] == "edited"
    assert {s["skill_id"]: s["accepted"] for s in r["ranked_skills"]}["commit-craft"] is True
    p = c.post("/v1/style-twin/package", json={"delay_ms": 800}).json()
    assert p["requested"] and p["draft_only"] and p["selected_skills"] == ["commit-craft"]
    c.post("/v1/style-twin/consent", json={"source_id": "local-git", "granted": False})
    events = [e["event"] for e in auditlog.entries()]
    assert {"style_twin_reviewed", "style_twin_package_requested", "style_twin_consent_revoked"} <= set(events)
    assert auditlog.verify()["ok"]
    assert c.post("/v1/style-twin/review", json={"accepted": ["nope"]}).status_code == 400


def test_mcp_tools():
    s = Server()
    d = s.call("style_twin_dashboard", {})
    assert d["ranked_skills"]
    assert s.call("style_twin_review", {"confirm": True})["review_status"] == "confirmed"
