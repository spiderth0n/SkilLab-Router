import io
import json
import tomllib

from skillab_router.friday import FridayAdapter, FridayClient, friday_config_toml, mcp_server_entry


def test_wake_word_is_stripped():
    assert FridayAdapter.clean("Hey Friday, write a poem") == "write a poem"
    assert FridayAdapter.clean("friday: list skills") == "list skills"
    assert FridayAdapter.clean("Fridays are great") == "Fridays are great"


def test_adapter_turn_and_pending_question(router):
    a = FridayAdapter(router)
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
    a = FridayAdapter(router)
    first = a.handle("Friday, write a cold email to a new sales lead")
    assert first.session_id == "friday"
    assert a.handle("make it shorter").skill["id"] == "cold-email"


def test_friday_config_matches_friday_loader_schema():
    cfg = tomllib.loads(friday_config_toml())
    servers = json.loads(cfg["tools"]["mcp"]["servers"])
    assert cfg["tools"]["mcp"]["enabled"] is True
    s = servers[0]
    assert s["name"] == "skillab-router" and s["command"] and isinstance(s["args"], list)
    assert "friday_ask" in s["include_tools"]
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
    c = FridayClient("http://friday:8000/", api_key="k")
    assert c.synthesize("hello", voice_id="v") == b"RIFFwav"
    assert seen["url"] == "http://friday:8000/v1/speech/synthesize" and seen["auth"] == "Bearer k"
    assert json.loads(seen["data"]) == {"text": "hello", "voice_id": "v"} and seen["method"] == "POST"
