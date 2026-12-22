"""Local audit log (audit-log Sentinel): router logging, CLI, HTTP and MCP access."""

from __future__ import annotations

import json

from fastapi.testclient import TestClient

from skillab_router import auditlog
from skillab_router.api import create_app
from skillab_router.mcp_server import Server


def events():
    return [e["event"] for e in auditlog.entries()]


def test_route_logs_routing_malskill_and_execution(router):
    res = router.route("Write a cold email to a new sales lead.")
    assert res.skill["id"] == "cold-email"
    ev = events()
    assert ev.count("routing_decision") == 1 and "malskill_verdict" in ev and "skill_execution" in ev
    rows = auditlog.query(event="routing_decision")
    assert rows[0]["skill"] == "cold-email" and rows[0]["source"] == "router"
    assert auditlog.verify()["ok"]


def test_heal_is_logged(router):
    from skillab_router import Router, RouterConfig
    from skillab_router.providers import make_provider

    r = Router(RouterConfig(), catalog=router.catalog, provider=make_provider("fake:drift"))
    res = r.route("Write unit tests for my Python payment module", clarify=False)
    assert res.status == "healed"
    assert "heal_attempt" in events() and auditlog.query(event="heal_outcome")[0]["outcome"] == "healed"
    assert auditlog.verify()["ok"]


def test_off_switch_and_redaction(router, monkeypatch):
    auditlog.record("other", details={"note": "password=hunter2hunter2"})
    assert "hunter2hunter2" not in auditlog.log_dir().joinpath("audit.jsonl").read_text(encoding="utf-8")
    monkeypatch.setenv("SKILLAB_AUDIT_LOG", "off")
    before = len(auditlog.entries())
    router.route("Write a cold email to a new sales lead.")
    assert len(auditlog.entries()) == before


def test_http_and_mcp_access(router):
    router.route("Write a cold email to a new sales lead.")
    client = TestClient(create_app())
    body = client.get("/v1/audit-log", params={"event": "skill_execution"}).json()
    assert body["count"] >= 1 and body["entries"][0]["event"] == "skill_execution"
    csv = client.get("/v1/audit-log", params={"format": "csv"})
    assert csv.status_code == 200 and csv.text.startswith("seq,ts,event")
    assert client.get("/v1/audit-log/verify").json()["ok"]
    assert client.get("/v1/audit-log/status").json()["network"].startswith("none")
    srv = Server()
    out = json.loads(srv.call("audit_log_query", {"event": "routing_decision"}) if isinstance(
        srv.call("audit_log_query", {"event": "routing_decision"}), str) else json.dumps(srv.call("audit_log_query", {})))
    assert out["count"] >= 1
    v = srv.call("audit_log_verify", {})
    assert (json.loads(v) if isinstance(v, str) else v)["ok"]


def test_audit_log_routes_and_is_not_a_healer(router):
    assert router.classify("Show me the local audit log of skill executions and heal attempts.").skill_id == "audit-log"
    ids = {s.id for s in router.catalog.healers()}
    assert "audit-log" not in ids and len(ids) == 14
