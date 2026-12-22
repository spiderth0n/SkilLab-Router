import io
import json
import tomllib

from skillab_router.ved import VedAdapter, VedClient, mcp_server_entry, ved_config_toml


def test_wake_word_is_stripped():
    assert VedAdapter.clean("Hey Friday, write a poem") == "write a poem"
    assert VedAdapter.clean("friday: list skills") == "list skills"
    assert VedAdapter.clean("Fridays are great") == "Fridays are great"


def test_adapter_turn_and_pending_question(router):
    a = VedAdapter(router)
    rep = a.handle("Friday, write a cold email to a new sales lead")
    assert rep.status == "ok" and rep.skill["id"] == "cold-email" and len(rep.speak.split()) < 80
    ask = a.handle("fix this python bug in my function")
    assert ask.needs_input and "Say first, second or third" in ask.speak
    done = a.handle("the second one", session_id=ask.session_id)
    assert done.status == "ok" and not done.needs_input
    text = done.as_text()
    assert text.splitlines()[0].startswith("SAY: ") and "OPTIONS: 1." in text and "DETAILS:" in text
    assert json.dumps(done.to_dict())
    again = a.handle("fix this python bug in my function", session_id="s9")
    fresh = a.handle("Please write a cold email to a new sales lead about our analytics product", session_id="s9")
    assert again.needs_input and fresh.skill["id"] == "cold-email"


def test_default_friday_session_keeps_context(router):
    a = VedAdapter(router)
    first = a.handle("Friday, write a cold email to a new sales lead")
    assert first.session_id == "friday"
    assert a.handle("make it shorter").skill["id"] == "cold-email"


def test_friday_config_matches_friday_loader_schema():
    cfg = tomllib.loads(ved_config_toml())
    servers = json.loads(cfg["tools"]["mcp"]["servers"])
    assert cfg["tools"]["mcp"]["enabled"] is True
    s = servers[0]
    assert s["name"] == "skillab-router" and s["command"] and isinstance(s["args"], list)
    assert "ved_ask" in s["include_tools"]
    http = mcp_server_entry("http", url="http://router:8788/mcp", token="abc")
    assert http == {"name": "skillab-router", "url": "http://router:8788/mcp", "token": "abc"}
    assert mcp_server_entry(provider="ollama:llama3.1")["env"] == {"SKILLAB_ROUTER_PROVIDER": "ollama:llama3.1"}


def test_friday_client_builds_tts_request(monkeypatch):
    seen = {}

    class Resp(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def fake_urlopen(req, timeout=0):
        seen.update(url=req.full_url, data=req.data, auth=req.headers.get("Authorization"), method=req.get_method())
        return Resp(b"RIFFwav")

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    c = VedClient("http://friday:8000/", api_key="k")
    assert c.synthesize("hello", voice_id="v") == b"RIFFwav"
    assert seen["url"] == "http://friday:8000/v1/speech/synthesize" and seen["auth"] == "Bearer k"
    assert json.loads(seen["data"]) == {"text": "hello", "voice_id": "v"} and seen["method"] == "POST"


def test_ved_wake_word_is_stripped_too():
    assert VedAdapter.clean("Hey Ved, write a poem") == "write a poem"
    assert VedAdapter.clean("ved: list skills") == "list skills"


def test_deprecated_friday_names_still_work(router):
    from typer.testing import CliRunner

    from skillab_router import friday as old
    from skillab_router.cli import app

    assert old.FridayAdapter is VedAdapter and old.friday_config_toml is ved_config_toml
    runner = CliRunner()
    assert runner.invoke(app, ["friday", "Friday,", "create", "an", "incident", "postmortem"]).stdout.startswith("SAY: ")
    assert "[tools.mcp]" in runner.invoke(app, ["friday-config"]).stdout
    from fastapi.testclient import TestClient

    from skillab_router.api import create_app

    c = TestClient(create_app(router))
    assert c.post("/v1/friday", json={"text": "Hey Friday, list skills"}).json() == c.post("/v1/ved", json={"text": "Hey Friday, list skills"}).json()
    from skillab_router.mcp_server import Server

    srv = Server(router)
    a = srv.call("friday_ask", {"text": "Friday, write a cold email to a new sales lead"})
    b = srv.call("ved_ask", {"text": "Friday, write a cold email to a new sales lead"})
    assert a == b
    from skillab_router.providers import REGISTRY, resolve_name

    assert resolve_name("friday") == "ved" and "ved" in REGISTRY
