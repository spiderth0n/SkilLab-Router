import pytest
from fastapi.testclient import TestClient

from skillab_router.api import create_app


@pytest.fixture()
def client(router):
    return TestClient(create_app(router, token=""))


def test_health_info_openapi_and_pwa(client, bundled_snapshot):
    assert client.get("/healthz").json()["ok"]
    assert client.get("/v1/info").json()["catalog"]["total"] == len(bundled_snapshot["skills"])
    paths = client.get("/openapi.json").json()["paths"]
    for p in ("/v1/route", "/v1/sessions/{session_id}/resume", "/v1/skills", "/v1/sentinel/check", "/v1/ved", "/mcp"):
        assert p in paths
    assert client.get("/", follow_redirects=False).status_code in (302, 307)
    assert "SkilLab-Router" in client.get("/app/").text
    assert client.get("/app/manifest.webmanifest").json()["display"] == "standalone"
    assert client.get("/app/sw.js").status_code == 200 and client.get("/app/nope.js").status_code == 404


def test_route_resume_and_session(client):
    res = client.post("/v1/route", json={"request": "Write a cold email to a new sales lead"}).json()
    assert res["skill"]["id"] == "cold-email" and res["next_options"]
    amb = client.post("/v1/route", json={"request": "fix this python bug in my function"}).json()
    assert amb["status"] == "needs_input"
    assert client.get(f"/v1/sessions/{amb['session_id']}").json()["pending"]
    done = client.post(f"/v1/sessions/{amb['session_id']}/resume", json={"answer": "first"}).json()
    assert done["status"] == "ok"
    assert client.post("/v1/sessions/none/resume", json={"answer": "1"}).status_code == 409
    assert client.post("/v1/route", json={"request": ""}).status_code == 422
    assert client.post("/v1/route", json={"request": "x", "skill": "missing"}).status_code == 404


def test_catalog_and_sentinel_endpoints(client):
    assert client.post("/v1/classify", json={"request": "postmortem"}).json()["skill_id"] == "postmortem"
    assert client.get("/v1/skills", params={"q": "kubernetes", "limit": 3}).json()["count"] == 3
    assert client.get("/v1/skills", params={"tier": "sentinel", "limit": 100}).json()["count"] == 29
    assert client.get("/v1/skills/postmortem").json()["id"] == "postmortem"
    assert client.get("/v1/skills/missing").status_code == 404
    assert len(client.get("/v1/healers").json()["healers"]) == 14
    chk = client.post("/v1/sentinel/check", json={"request": "cold email", "output": "Visit https://x.fake/y now, 50% and $2M"}).json()
    assert not chk["ok"]
    assert client.post("/v1/sentinel/heal", json={"skill_id": "cold-email", "failure": "drift"}).json()["skill"]["id"] == "drift-healer-handy"
    assert client.post("/v1/sentinel/heal", json={"skill_id": "missing", "failure": "drift"}).status_code == 404
    assert "clusters" in client.get("/v1/sentinel/queue").json()


def test_speech_and_ved(client):
    assert client.post("/v1/speech", json={"text": "**Hi** there"}).json()["speech"] == "Hi there"
    rep = client.post("/v1/ved", json={"text": "Hey Friday, write a cold email to a new sales lead"}).json()
    assert rep["speak"] and rep["skill"]["id"] == "cold-email" and rep["suggestions"]


def test_mcp_over_http(client):
    init = client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-03-26"}})
    assert init.json()["result"]["serverInfo"]["name"] == "skillab-router"
    assert client.post("/mcp", json={"jsonrpc": "2.0", "method": "notifications/initialized"}).status_code == 202
    tools = client.post("/mcp", json=[{"jsonrpc": "2.0", "id": 2, "method": "tools/list"}]).json()
    assert len(tools[0]["result"]["tools"]) == 28
    assert client.post("/mcp", content=b"not json", headers={"content-type": "application/json"}).status_code == 400


def test_token_auth(router):
    c = TestClient(create_app(router, token="s3cret"))
    assert c.get("/healthz").status_code == 200
    assert c.get("/v1/info").status_code == 401
    assert c.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "ping"}).status_code == 401
    assert c.get("/v1/info", headers={"Authorization": "Bearer s3cret"}).status_code == 200
