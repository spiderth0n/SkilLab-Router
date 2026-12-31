"""Tests for the SkilLab V2 Discovery Package pipeline (identify -> absorb -> virtualize -> implement)
across Python library, CLI, MCP, and HTTP API interfaces.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from skillab_router import discovery as disc
from skillab_router.api import create_app
from skillab_router.cli import app as cli_app
from skillab_router.config import RouterConfig
from skillab_router.mcp_server import Server
from skillab_router.router import Router


def _make_router() -> Router:
    return Router(RouterConfig(provider="fake", catalog="bundled", malskill=False))


def test_study_tracker_consent_pii_and_lifecycle(tmp_path: Path):
    # Refuses without explicit consent and privacy notice ack
    refused = disc.start_study("user-1", period_days=7, consent_granted=False, privacy_notice_ack=True, storage_dir=tmp_path)
    assert refused["started"] is False
    assert refused["status"] == "consent_required"
    assert "Privacy Notice" in refused["privacy_notice"]

    # Invalid period rejected
    with pytest.raises(ValueError):
        disc.start_study("user-1", period_days=30, consent_granted=True, privacy_notice_ack=True, storage_dir=tmp_path)

    # Start 14-day study with explicit opt-in
    started = disc.start_study(
        "user-1",
        period_days=14,
        consent_granted=True,
        privacy_notice_ack=True,
        names_to_scrub=["Satya Rao"],
        storage_dir=tmp_path,
        study_id="study-alpha",
    )
    assert started["started"] is True
    assert started["period_days"] == 14
    assert started["next_intake_question"]["id"] == "why_ai"

    # Ved conversational intake scrubs PII before local storage
    ans = disc.record_intake_answer(
        "study-alpha",
        "why_ai",
        "I am Satya Rao, mail me at satya@example.com to automate coding and security audits.",
        storage_dir=tmp_path,
    )
    assert ans["pii_redactions"] >= 2
    assert "satya@example.com" not in ans["scrubbed_answer"]
    assert "Satya Rao" not in ans["scrubbed_answer"]

    disc.record_intake_answer("study-alpha", "target_goal", "Automate Python security review and API docs", storage_dir=tmp_path)
    disc.record_intake_answer("study-alpha", "languages", "English, Gujarati and Marathi", storage_dir=tmp_path)

    # Record events with PII scrubbing
    ev = disc.record_event(
        "study-alpha",
        prompt_summary="Review PR for alice@corp.org with phone +1-415-555-0199",
        capability_area="coding",
        language="gu",
        chained_steps=3,
        used_tools=True,
        used_sandbox=True,
        token_estimate=420,
        timestamp="2026-12-31T10:00:00Z",
        storage_dir=tmp_path,
    )
    assert ev["recorded"] is True
    assert ev["pii_redactions"] >= 1
    raw_jsonl = (tmp_path / "study-alpha" / "events.jsonl").read_text(encoding="utf-8")
    assert "alice@corp.org" not in raw_jsonl

    # Pause blocks recording; resume re-enables
    disc.pause_study("study-alpha", storage_dir=tmp_path)
    blocked = disc.record_event("study-alpha", prompt_summary="Should not record", storage_dir=tmp_path)
    assert blocked["recorded"] is False
    disc.resume_study("study-alpha", storage_dir=tmp_path)

    # Usage profile aggregates cleanly
    profile = disc.build_usage_profile("study-alpha", storage_dir=tmp_path)
    assert profile["event_count"] == 1
    assert profile["days_observed"] == 1
    assert profile["chained_event_ratio"] == 1.0
    assert profile["languages_observed"] == {"gu": 1}

    # Stop prevents resume; delete permanently removes local data
    disc.stop_study("study-alpha", storage_dir=tmp_path)
    with pytest.raises(ValueError):
        disc.resume_study("study-alpha", storage_dir=tmp_path)

    deleted = disc.delete_study("study-alpha", storage_dir=tmp_path)
    assert deleted["deleted"] is True
    assert not (tmp_path / "study-alpha").exists()


def test_proficiency_vm_sizing_and_paid_handover_e2e(tmp_path: Path):
    r = _make_router()
    usage_profile = {
        "study_id": "study-e2e",
        "event_count": 6,
        "days_observed": 5,
        "capability_areas": {"coding": 4, "security": 2},
        "languages_observed": {"en": 4, "gu": 2},
        "chained_event_ratio": 0.33,
        "tool_use_ratio": 0.5,
        "sandbox_use_ratio": 0.25,
        "pii_redactions_total": 3,
        "intake": {
            "why_ai": "Build reliable engineering workflows",
            "target_goal": "Python security testing and API documentation",
            "languages": "English, Gujarati, Marathi",
        },
    }

    scored = disc.score_proficiency(usage_profile, catalog=r.catalog, max_skills=6)
    assert "DRAFT" in scored["spec_status"]
    assert 0 <= scored["overall_score"] <= 100
    assert scored["gap"]["gap_score"] == 100 - scored["overall_score"]
    combo = scored["target_combination"]
    assert len(combo["skill_ids"]) >= 3
    assert "gu" in combo["languages"] and "mr" in combo["languages"]

    # Deterministic VM sizing
    layout1 = disc.size_vms(
        combo["skills"],
        languages=combo["languages"],
        sandbox_requirements={combo["skill_ids"][0]: "untrusted"},
        concurrency=2,
    )
    layout2 = disc.size_vms(
        combo["skills"],
        languages=combo["languages"],
        sandbox_requirements={combo["skill_ids"][0]: "untrusted"},
        concurrency=2,
    )
    assert layout1 == layout2
    group_names = {g["group"] for g in layout1["isolation_groups"]}
    assert "untrusted_sandbox" in group_names
    assert "language_runtime" in group_names
    assert layout1["totals"]["vm_count"] >= 3

    # Quote is paid, never free, and marked PLACEHOLDER
    quote = disc.quote_combination(
        skills=combo["skill_ids"],
        languages=combo["languages"],
        vm_layout=layout1,
        gap_score=scored["gap"]["gap_score"],
    )
    assert quote["free_tier"] is False
    assert quote["total_price"] > 0
    assert "PLACEHOLDER" in quote["price_table_status"]

    # Handover refused without entitlement
    no_ent = disc.build_handover(
        customer_id="cust-1",
        skills=combo["skill_ids"],
        languages=combo["languages"],
        vm_layout=layout1,
        gap_score=scored["gap"]["gap_score"],
        qg_chained_score=100,
    )
    assert no_ent["handed_over"] is False
    assert no_ent["status"] == "entitlement_required"

    # Sign offline entitlement with runtime-only test key
    test_key = "offline-test-verify-key-not-a-prod-secret"
    ent = disc.sign_entitlement(
        customer_id="cust-1",
        combination_id=combo["combination_hash"],
        quoted_amount=quote["total_price"],
        signing_key=test_key,
    )

    # Handover refused if QG chained < 100
    bad_qg = disc.build_handover(
        customer_id="cust-1",
        skills=combo["skill_ids"],
        languages=combo["languages"],
        vm_layout=layout1,
        gap_score=scored["gap"]["gap_score"],
        qg_chained_score=95,
        entitlement=ent,
        verification_key=test_key,
    )
    assert bad_qg["handed_over"] is False
    assert bad_qg["status"] == "qg_gate_failed"

    # Handover succeeds when paid entitlement verifies offline AND QG=100
    out_dir = tmp_path / "handover-bundle"
    ok = disc.build_handover(
        customer_id="cust-1",
        skills=combo["skill_ids"],
        languages=combo["languages"],
        vm_layout=layout1,
        gap_score=scored["gap"]["gap_score"],
        qg_chained_score=100,
        entitlement=ent,
        verification_key=test_key,
        output_dir=out_dir,
    )
    assert ok["handed_over"] is True
    assert set(ok["bundle_files"]) == {".env.template", "README-HANDOVER.md", "delivery_manifest.json", "docker-compose.override.yml"}
    # Verify no verification key leaked into bundle
    for fname in ok["bundle_files"]:
        assert test_key not in (out_dir / fname).read_text(encoding="utf-8")


def test_discovery_mcp_http_and_cli_interfaces(tmp_path: Path):
    r = _make_router()

    # 1. MCP interface
    srv = Server(r)
    tool_names = {t["name"] for t in srv.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})["result"]["tools"]}
    assert {"discovery_study", "discovery_proficiency_score", "discovery_vm_sizing", "discovery_handover"} <= tool_names

    mcp_start = srv.call(
        "discovery_study",
        {"action": "start", "user_id": "mcp-u", "period_days": 7, "consent_granted": True, "privacy_notice_ack": True, "storage_dir": str(tmp_path), "study_id": "mcp-s1"},
    )
    assert mcp_start["started"] is True
    mcp_vms = srv.call("discovery_vm_sizing", {"skills": ["tdd-guide", "pii-scrubber"], "languages": ["en", "gu"]})
    assert mcp_vms["totals"]["vm_count"] >= 2

    # 2. HTTP interface
    client = TestClient(create_app(r, token=""))
    resp = client.post(
        "/v1/discovery/vm-sizing",
        json={"skills": ["tdd-guide", "pii-scrubber"], "languages": ["en", "mr"], "concurrency": 1},
    )
    assert resp.status_code == 200
    vm_data = resp.json()
    assert vm_data["totals"]["vm_count"] >= 2

    q_resp = client.post(
        "/v1/discovery/handover/quote",
        json={"skills": ["tdd-guide", "pii-scrubber"], "languages": ["en", "mr"], "vm_layout": vm_data, "gap_score": 60},
    )
    assert q_resp.status_code == 200
    assert q_resp.json()["free_tier"] is False

    # 3. CLI interface
    runner = CliRunner()
    cli_res = runner.invoke(cli_app, ["discovery", "size-vms", "--skills", "tdd-guide,pii-scrubber", "--languages", "en,gu", "--json"])
    assert cli_res.exit_code == 0, cli_res.output
    parsed = json.loads(cli_res.output)
    assert parsed["totals"]["vm_count"] >= 2
