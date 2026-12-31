"""Tests for real-model default auto-selection across Python, CLI, MCP and HTTP."""

from __future__ import annotations

import httpx
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from skillab_router import Router, RouterConfig, cli
from skillab_router.api import create_app
from skillab_router.mcp_server import Server
from skillab_router.providers import CredentialStore, FakeProvider, make_provider
from skillab_router.providers.ollama import OllamaProvider


def _ollama_tags(models: list[str], status: int = 200) -> httpx.MockTransport:
    def handler(req: httpx.Request) -> httpx.Response:
        if status != 200:
            return httpx.Response(status)
        return httpx.Response(200, json={"models": [{"name": m} for m in models]})
    return httpx.MockTransport(handler)


def test_auto_selects_reachable_ollama_small_model(monkeypatch):
    monkeypatch.delenv("SKILLAB_ROUTER_PROVIDER", raising=False)
    store = CredentialStore(env={}, use_keyring=False)
    p = make_provider(store=store, ollama_transport=_ollama_tags(["llama3.1:latest", "qwen2.5:1.5b"]))
    assert isinstance(p, OllamaProvider)
    assert p.model == "qwen2.5:1.5b"
    assert p.selection_source == "auto:ollama"
    assert p.fallback_warning is None


def test_auto_selects_configured_provider_when_ollama_unreachable(monkeypatch):
    monkeypatch.delenv("SKILLAB_ROUTER_PROVIDER", raising=False)
    store = CredentialStore(env={"OPENAI_API_KEY": "sk-test-1234567890"}, use_keyring=False)
    p = make_provider(store=store, ollama_transport=_ollama_tags([], status=503))
    assert p.name == "openai"
    assert p.selection_source == "auto:configured:openai"
    assert p.fallback_warning is None


def test_auto_falls_back_to_fake_with_warning_and_next_options(monkeypatch, catalog):
    monkeypatch.delenv("SKILLAB_ROUTER_PROVIDER", raising=False)
    monkeypatch.setattr("skillab_router.providers.probe_ollama", lambda *a, **kw: None)

    # Python API
    r = Router(RouterConfig(), catalog=catalog)
    assert isinstance(r.provider.inner, FakeProvider)
    assert r.provider.inner.selection_source == "auto:fake_fallback"
    info = r.info()
    assert "warning" in info["provider"] and info["provider"]["next_options"]
    res = r.route("Create an incident postmortem", clarify=False)
    assert any("fake model" in n for n in res.notes)
    assert res.next_options

    # CLI
    cli._router.clear()
    runner = CliRunner()
    out = runner.invoke(cli.app, ["route", "Create an incident postmortem", "--no-clarify"])
    assert out.exit_code == 0 and "fake model" in out.output

    # HTTP
    client = TestClient(create_app(r))
    h_info = client.get("/v1/info").json()
    assert "warning" in h_info["provider"]
    h_route = client.post("/v1/route", json={"request": "Create an incident postmortem", "clarify": False}).json()
    assert any("fake model" in n for n in h_route["notes"])

    # MCP
    import json
    srv = Server(r)
    m_info_raw = srv.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "router_info", "arguments": {}}})
    m_info = json.loads(m_info_raw["result"]["content"][0]["text"])
    assert "warning" in m_info["provider"]
    m_route_raw = srv.handle({"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "route_request", "arguments": {"request": "Create an incident postmortem", "clarify": False}}})
    m_route = json.loads(m_route_raw["result"]["content"][0]["text"])
    assert any("fake model" in n for n in m_route["notes"])


def test_explicit_fake_silences_fallback_warning(monkeypatch, catalog):
    monkeypatch.delenv("SKILLAB_ROUTER_PROVIDER", raising=False)
    monkeypatch.setattr("skillab_router.providers.probe_ollama", lambda *a, **kw: None)
    r = Router(RouterConfig(provider="fake"), catalog=catalog)
    assert r.provider.inner.selection_source == "explicit"
    assert r.provider.inner.fallback_warning is None
    res = r.route("Create an incident postmortem", clarify=False)
    assert not any("fake model" in n for n in res.notes)
