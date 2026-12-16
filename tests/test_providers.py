"""Offline request/response-shape tests for every adapter, using httpx.MockTransport (no network, no keys)."""

import json

import httpx
import pytest

from skillab_router.providers import (
    REGISTRY,
    Capabilities,
    CredentialStore,
    FakeProvider,
    ModelProvider,
    ProviderError,
    get_provider_class,
    load_providers,
    make_provider,
)

MSGS = [{"role": "system", "content": "sys"}, {"role": "user", "content": "Request: hi"}]
KEY = "sk-test-0123456789abcdefSECRET"


def mock(reply, status=200, stream_lines=None):
    seen = {}

    def handler(req: httpx.Request):
        seen.update(url=str(req.url), headers=dict(req.headers), body=json.loads(req.content or b"{}"))
        if stream_lines is not None:
            return httpx.Response(status, content="\n".join(stream_lines).encode())
        return httpx.Response(status, json=reply) if not isinstance(reply, str) else httpx.Response(status, text=reply)

    return httpx.MockTransport(handler), seen


def make(spec, transport, **kw):
    return make_provider(spec, store=CredentialStore(env={}, use_keyring=False), transport=transport, **kw)


def test_registry_has_all_builtins():
    names = set(load_providers())
    assert {"fake", "openai", "xai", "friday", "anthropic", "ollama", "cloudflare", "gemini", "emergent"} <= names
    assert "example" not in names  # _template.py is not loaded
    for cls in REGISTRY.values():
        assert issubclass(cls, ModelProvider) and isinstance(cls.capabilities, Capabilities) and cls.description


def test_aliases():
    assert get_provider_class("claude").name == "anthropic" and get_provider_class("grok").name == "xai"
    assert get_provider_class("google").name == "gemini" and get_provider_class("emergent-llm").name == "emergent"
    assert get_provider_class("workers-ai").name == "cloudflare" and get_provider_class("mock").name == "fake"
    with pytest.raises(ProviderError):
        get_provider_class("nope")


# ---------------------------------------------------------------- OpenAI


def test_openai_shape_and_stream():
    t, seen = mock({"choices": [{"message": {"content": "ok"}, "finish_reason": "length"}], "model": "gpt-x", "usage": {"total_tokens": 3}})
    p = make("openai:gpt-x", t, api_key=KEY)
    c = p.complete(MSGS, max_tokens=50, json_mode=True)
    assert seen["url"] == "https://api.openai.com/v1/chat/completions"
    assert seen["headers"]["authorization"] == f"Bearer {KEY}"
    assert seen["body"]["response_format"] == {"type": "json_object"} and seen["body"]["max_tokens"] == 50
    assert seen["body"]["model"] == "gpt-x" and c.text == "ok" and c.finish_reason == "length" and c.usage["total_tokens"] == 3
    t2, seen2 = mock(None, stream_lines=['data: {"choices":[{"delta":{"content":"po"}}]}', "", 'data: {"choices":[{"delta":{"content":"ng"}}]}', "data: [DONE]"])
    assert "".join(make("openai:gpt-x", t2, api_key=KEY).stream(MSGS)) == "pong" and seen2["body"]["stream"] is True


def test_openai_compatible_base_url_without_key():
    t, seen = mock({"choices": [{"message": {"content": "hi"}}]})
    p = make("openai:local-model@http://localhost:1234/v1", t)
    assert p.complete(MSGS).text == "hi"
    assert seen["url"] == "http://localhost:1234/v1/chat/completions" and "authorization" not in seen["headers"]


def test_openai_needs_key_for_openai_com():
    t, _ = mock({})
    with pytest.raises(ProviderError, match="api_key"):
        make("openai", t).complete(MSGS)


def test_xai_and_friday_presets():
    t, seen = mock({"choices": [{"message": {"content": "x"}}]})
    make("xai:grok-3", t, api_key=KEY).complete(MSGS)
    assert seen["url"] == "https://api.x.ai/v1/chat/completions"
    make("friday", t).complete(MSGS)
    assert seen["url"] == "http://localhost:8000/v1/chat/completions" and seen["body"]["model"] == "qwen3.5:2b"
    with pytest.raises(ProviderError, match="XAI_API_KEY"):
        make("xai", t)


# ---------------------------------------------------------------- Anthropic


def test_anthropic_shape_and_stream():
    t, seen = mock({"content": [{"type": "text", "text": "hi"}], "stop_reason": "max_tokens", "model": "claude-x"})
    c = make("anthropic:claude-x", t, api_key=KEY).complete(MSGS)
    assert seen["url"] == "https://api.anthropic.com/v1/messages"
    assert seen["headers"]["x-api-key"] == KEY and seen["headers"]["anthropic-version"] == "2023-06-01"
    assert seen["body"]["system"] == "sys" and seen["body"]["messages"] == [{"role": "user", "content": "Request: hi"}]
    assert c.finish_reason == "length" and c.text == "hi"
    lines = ["event: content_block_delta", 'data: {"type":"content_block_delta","delta":{"type":"text_delta","text":"po"}}',
             'data: {"type":"content_block_delta","delta":{"type":"text_delta","text":"ng"}}', 'data: {"type":"message_stop"}']
    t2, _ = mock(None, stream_lines=lines)
    assert "".join(make("anthropic", t2, api_key=KEY).stream(MSGS)) == "pong"


def test_anthropic_requires_key():
    with pytest.raises(ProviderError, match="ANTHROPIC_API_KEY"):
        make("anthropic", None)


# ---------------------------------------------------------------- Ollama


def test_ollama_shape_and_stream():
    t, seen = mock({"message": {"content": "{}"}, "done_reason": "stop", "eval_count": 3})
    c = make("ollama:llama3.1", t, host="http://h:11434/").complete(MSGS, max_tokens=9, json_mode=True)
    assert seen["url"] == "http://h:11434/api/chat" and seen["body"]["format"] == "json"
    assert seen["body"]["options"]["num_predict"] == 9 and seen["body"]["stream"] is False and c.usage["completion_tokens"] == 3
    t2, _ = mock(None, stream_lines=['{"message":{"content":"po"},"done":false}', '{"message":{"content":"ng"},"done":true}'])
    assert "".join(make("ollama", t2, host="h:11434").stream(MSGS)) == "pong"


# ---------------------------------------------------------------- Cloudflare Workers AI


def test_cloudflare_native_shape_and_stream():
    t, seen = mock({"result": {"response": "hello", "usage": {"prompt_tokens": 4}}, "success": True, "errors": []})
    p = make("cloudflare:@cf/meta/llama-3.1-8b-instruct", t, account_id="acc123", api_token=KEY)
    c = p.complete(MSGS, max_tokens=20)
    assert seen["url"] == "https://api.cloudflare.com/client/v4/accounts/acc123/ai/run/@cf/meta/llama-3.1-8b-instruct"
    assert seen["headers"]["authorization"] == f"Bearer {KEY}"
    assert seen["body"] == {"messages": MSGS, "max_tokens": 20} and c.text == "hello" and c.usage["prompt_tokens"] == 4
    t2, _ = mock(None, stream_lines=['data: {"response":"po"}', 'data: {"response":"ng"}', "data: [DONE]"])
    assert "".join(make("cloudflare", t2, account_id="a", api_token=KEY).stream(MSGS)) == "pong"


def test_cloudflare_openai_mode():
    t, seen = mock({"choices": [{"message": {"content": "hi"}}]})
    p = make("cf:@cf/meta/llama-3.1-8b-instruct", t, account_id="acc", api_token=KEY, mode="openai")
    assert p.complete(MSGS, json_mode=True).text == "hi"
    assert seen["url"] == "https://api.cloudflare.com/client/v4/accounts/acc/ai/v1/chat/completions"
    assert seen["body"]["model"] == "@cf/meta/llama-3.1-8b-instruct"


def test_cloudflare_errors_and_requirements():
    t, _ = mock({"success": False, "errors": [{"message": "model not found"}], "result": None})
    with pytest.raises(ProviderError, match="model not found"):
        make("cloudflare", t, account_id="a", api_token=KEY).complete(MSGS)
    with pytest.raises(ProviderError, match="CLOUDFLARE_ACCOUNT_ID"):
        make("cloudflare", t, api_token=KEY)


# ---------------------------------------------------------------- errors never leak keys


@pytest.mark.parametrize("spec,kw", [("openai", {"api_key": KEY}), ("anthropic", {"api_key": KEY}),
                                     ("cloudflare", {"account_id": "a", "api_token": KEY}), ("xai", {"api_key": KEY}),
                                     ("gemini", {"api_key": KEY}), ("gemini", {"api_key": KEY, "mode": "openai"}),
                                     ("emergent", {"api_key": "sk-emergent-test0123456789abcdefSECRET"})])
def test_http_errors_are_masked(spec, kw):
    key = kw.get("api_key") or kw.get("api_token")
    t, _ = mock(f"invalid key {key}", status=401)
    with pytest.raises(ProviderError) as ei:
        make(spec, t, **kw).complete(MSGS)
    assert key not in str(ei.value) and "HTTP 401" in str(ei.value)
    assert key not in repr(make(spec, t, **kw))


def test_unreachable_host_is_a_provider_error():
    def boom(req):
        raise httpx.ConnectError("refused")

    with pytest.raises(ProviderError, match="cannot reach"):
        make("ollama", httpx.MockTransport(boom)).complete(MSGS)


def test_bad_reply_shapes():
    for spec, kw in [("openai", {"api_key": KEY}), ("anthropic", {"api_key": KEY}), ("ollama", {})]:
        t, _ = mock({"weird": True})
        with pytest.raises(ProviderError, match="unexpected"):
            make(spec, t, **kw).complete(MSGS)
    t, _ = mock("not json")
    with pytest.raises(ProviderError, match="non-JSON"):
        make("ollama", t).complete(MSGS)


def test_unknown_setting_rejected():
    with pytest.raises(ProviderError, match="unknown setting"):
        make("ollama", None, api_key="x")


# ---------------------------------------------------------------- the fake is a provider like any other


def test_fake_is_default_and_selectable(monkeypatch, tmp_path):
    assert isinstance(make_provider(), FakeProvider)
    monkeypatch.setenv("SKILLAB_ROUTER_PROVIDER", "fake:drift")
    assert make_provider().faults == ["drift"]
    monkeypatch.delenv("SKILLAB_ROUTER_PROVIDER")
    store = CredentialStore(env={}, use_keyring=False)
    store.set_default("fake:format_loss!")
    p = make_provider(store=store)
    assert p.faults == ["format_loss"] and p.persistent


def test_fake_faults_order_stream_and_determinism():
    p = make_provider("fake:drift,format_loss")
    user = [{"role": "system", "content": "s"}, {"role": "user", "content": "Request: write tests"}]
    assert "tomatoes" in json.loads(p.complete(user).text)["summary"]
    assert not p.complete(user).text.startswith("{")
    assert json.loads(p.complete(user).text)["summary"].startswith("I used")
    assert make_provider("fake:overflow!").complete(user).finish_reason == "length"
    assert FakeProvider().complete(MSGS).text == "".join(FakeProvider().stream(MSGS))
    with pytest.raises(ProviderError):
        make_provider("fake:bogus")
    assert FakeProvider.capabilities.offline and not FakeProvider.capabilities.requires_key


def test_base_stream_default():
    class One(ModelProvider):
        name = "one-test"

        def complete(self, messages, max_tokens=1200, json_mode=False):
            from skillab_router.providers import Completion

            return Completion("whole")

    assert list(One().stream(MSGS)) == ["whole"] and One().describe()["name"] == "one-test"


# ---------------------------------------------------------------- xAI Grok


def test_xai_grok_shape_stream_and_key():
    t, seen = mock({"choices": [{"message": {"content": "pong"}, "finish_reason": "stop"}], "model": "grok-x"})
    c = make("grok:grok-x", t, api_key=KEY).complete(MSGS, json_mode=True)
    assert seen["url"] == "https://api.x.ai/v1/chat/completions" and seen["headers"]["authorization"] == f"Bearer {KEY}"
    assert seen["body"]["model"] == "grok-x" and seen["body"]["messages"][0]["role"] == "system" and c.text == "pong"
    assert make("xai", t, api_key=KEY).model == get_provider_class("xai").default_model
    t2, _ = mock(None, stream_lines=['data: {"choices":[{"delta":{"content":"po"}}]}', 'data: {"choices":[{"delta":{"content":"ng"}}]}', "data: [DONE]"])
    assert "".join(make("xai", t2, api_key=KEY).stream(MSGS)) == "pong"
    with pytest.raises(ProviderError, match="XAI_API_KEY"):
        make("xai", t)


# ---------------------------------------------------------------- Gemini


def test_gemini_native_shape():
    reply = {"candidates": [{"content": {"role": "model", "parts": [{"text": "he"}, {"text": "llo"}]}, "finishReason": "MAX_TOKENS"}],
             "usageMetadata": {"totalTokenCount": 7}, "modelVersion": "gemini-x-001"}
    t, seen = mock(reply)
    msgs = MSGS + [{"role": "assistant", "content": "earlier"}, {"role": "user", "content": "again"}]
    c = make("gemini:gemini-x", t, api_key=KEY).complete(msgs, max_tokens=50, json_mode=True)
    assert seen["url"] == "https://generativelanguage.googleapis.com/v1beta/models/gemini-x:generateContent"
    assert seen["headers"]["x-goog-api-key"] == KEY and KEY not in seen["url"] and "authorization" not in seen["headers"]
    b = seen["body"]
    assert b["systemInstruction"] == {"parts": [{"text": "sys"}]}
    assert [m["role"] for m in b["contents"]] == ["user", "model", "user"] and b["contents"][1]["parts"][0]["text"] == "earlier"
    assert b["generationConfig"]["maxOutputTokens"] == 50 and b["generationConfig"]["responseMimeType"] == "application/json"
    assert c.text == "hello" and c.finish_reason == "length" and c.model == "gemini-x-001" and c.usage["totalTokenCount"] == 7


def test_gemini_native_stream_and_errors():
    t, seen = mock(None, stream_lines=['data: {"candidates":[{"content":{"parts":[{"text":"hel"}]}}]}', "",
                                       'data: {"candidates":[{"content":{"parts":[{"text":"lo"}]},"finishReason":"STOP"}]}'])
    assert "".join(make("gemini:gemini-x", t, api_key=KEY).stream(MSGS)) == "hello"
    assert seen["url"].endswith("/models/gemini-x:streamGenerateContent?alt=sse")
    t2, _ = mock({"promptFeedback": {"blockReason": "SAFETY"}})
    with pytest.raises(ProviderError, match="SAFETY"):
        make("gemini", t2, api_key=KEY).complete(MSGS)
    with pytest.raises(ProviderError, match="GEMINI_API_KEY"):
        make("gemini", t2)
    with pytest.raises(ProviderError, match="mode"):
        make("gemini", t2, api_key=KEY, mode="grpc")


def test_gemini_openai_mode_and_google_api_key_env():
    t, seen = mock({"choices": [{"message": {"content": "ok"}}]})
    c = make("gemini:gemini-x", t, api_key=KEY, mode="openai").complete(MSGS)
    assert seen["url"] == "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions"
    assert seen["headers"]["authorization"] == f"Bearer {KEY}" and seen["body"]["model"] == "gemini-x" and c.text == "ok"
    p = make_provider("gemini", store=CredentialStore(env={"GOOGLE_API_KEY": KEY}, use_keyring=False), transport=t)
    assert p.config["api_key"] == KEY
    p = make_provider("gemini", store=CredentialStore(env={"GEMINI_API_KEY": "sk-gem-primary-test", "GOOGLE_API_KEY": KEY}, use_keyring=False), transport=t)
    assert p.config["api_key"] == "sk-gem-primary-test"


# ---------------------------------------------------------------- Emergent

EKEY = "sk-emergent-test0123456789abcdefSECRET"


def test_emergent_shape_and_base_url():
    t, seen = mock({"choices": [{"message": {"content": "hi"}}], "model": "claude-sonnet-4-5"})
    c = make("emergent:claude-sonnet-4-5", t, api_key=EKEY).complete(MSGS)
    assert seen["url"] == "https://integrations.emergentagent.com/llm/chat/completions"
    assert seen["headers"]["authorization"] == f"Bearer {EKEY}" and seen["body"]["model"] == "claude-sonnet-4-5" and c.text == "hi"
    make("emergent:gemini-x", t, api_key=EKEY, base_url="https://proxy.example/llm/").complete(MSGS)
    assert seen["url"] == "https://proxy.example/llm/chat/completions"
    p = make_provider("emergent", store=CredentialStore(env={"EMERGENT_LLM_KEY": EKEY, "EMERGENT_BASE_URL": "https://x.example/v1"}, use_keyring=False), transport=t)
    assert p.base_url == "https://x.example/v1"


def test_emergent_key_prefix_is_validated_and_masked():
    t, _ = mock({})
    bad = "sk-proj-test0123456789abcdefSECRET"
    with pytest.raises(ProviderError, match="sk-emergent-") as ei:
        make("emergent", t, api_key=bad)
    assert bad not in str(ei.value) and "sk-…CRET" in str(ei.value)
    with pytest.raises(ProviderError, match="EMERGENT_LLM_KEY"):
        make("emergent", t)
