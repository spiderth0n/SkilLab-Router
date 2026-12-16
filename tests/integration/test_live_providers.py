"""Live calls to real providers. Opt-in only: run with  pytest -m integration  (default runs exclude them).

Each hosted provider is skipped unless its credentials are in the environment. Ollama is skipped when no server answers on
OLLAMA_HOST, unless SKILLAB_REQUIRE_OLLAMA=1: then a missing or broken Ollama is a test FAILURE, never a skip. The nightly
workflow (.github/workflows/nightly.yml) and the PR smoke job set it, so a broken Ollama adapter fails loudly.
"""

import json
import os
import urllib.request

import pytest

from skillab_router import Router, RouterConfig
from skillab_router.providers import make_provider

MSGS = [{"role": "system", "content": "Reply with the single word: pong"}, {"role": "user", "content": "ping"}]
OLLAMA_HOST = os.environ.get("OLLAMA_HOST", "http://localhost:11434")
OLLAMA_MODEL = os.environ.get("OLLAMA_MODEL", "llama3.1")
REQUIRE_OLLAMA = os.environ.get("SKILLAB_REQUIRE_OLLAMA", "").lower() in ("1", "true", "yes")


def _ollama_up() -> bool:
    try:
        with urllib.request.urlopen(OLLAMA_HOST.rstrip("/") + "/api/tags", timeout=2) as r:
            return r.status == 200
    except Exception:  # noqa: BLE001
        return False


def _skip_ollama() -> bool:
    return not REQUIRE_OLLAMA and not _ollama_up()


CASES = [
    pytest.param("openai:" + os.environ.get("OPENAI_MODEL", "gpt-4o-mini"), marks=[pytest.mark.openai, pytest.mark.skipif(
        not os.environ.get("OPENAI_API_KEY"), reason="OPENAI_API_KEY not set")], id="openai"),
    pytest.param("anthropic:" + os.environ.get("ANTHROPIC_MODEL", "claude-3-5-haiku-latest"), marks=[pytest.mark.anthropic, pytest.mark.skipif(
        not os.environ.get("ANTHROPIC_API_KEY"), reason="ANTHROPIC_API_KEY not set")], id="anthropic"),
    pytest.param("ollama:" + OLLAMA_MODEL, marks=[pytest.mark.ollama, pytest.mark.skipif(
        _skip_ollama(), reason="no Ollama server on OLLAMA_HOST (set SKILLAB_REQUIRE_OLLAMA=1 to make this a failure)")], id="ollama"),
    pytest.param("cloudflare:" + os.environ.get("CLOUDFLARE_MODEL", "@cf/meta/llama-3.1-8b-instruct"), marks=[pytest.mark.cloudflare, pytest.mark.skipif(
        not (os.environ.get("CLOUDFLARE_ACCOUNT_ID") and os.environ.get("CLOUDFLARE_API_TOKEN")), reason="Cloudflare credentials not set")], id="cloudflare"),
    pytest.param("xai" + (":" + os.environ["XAI_MODEL"] if os.environ.get("XAI_MODEL") else ""), marks=[pytest.mark.xai, pytest.mark.skipif(
        not os.environ.get("XAI_API_KEY"), reason="XAI_API_KEY not set")], id="xai"),
    pytest.param("gemini" + (":" + os.environ["GEMINI_MODEL"] if os.environ.get("GEMINI_MODEL") else ""), marks=[pytest.mark.gemini, pytest.mark.skipif(
        not (os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")), reason="GEMINI_API_KEY / GOOGLE_API_KEY not set")], id="gemini"),
    pytest.param("emergent" + (":" + os.environ["EMERGENT_MODEL"] if os.environ.get("EMERGENT_MODEL") else ""), marks=[pytest.mark.emergent, pytest.mark.skipif(
        not os.environ.get("EMERGENT_LLM_KEY"), reason="EMERGENT_LLM_KEY not set")], id="emergent"),
]


@pytest.mark.integration
@pytest.mark.parametrize("spec", CASES)
def test_complete_and_stream(spec):
    p = make_provider(spec)
    assert p.complete(MSGS, max_tokens=16).text.strip()
    assert "".join(p.stream(MSGS, max_tokens=16)).strip()


@pytest.mark.integration
@pytest.mark.parametrize("spec", CASES)
def test_router_end_to_end(spec):
    res = Router(RouterConfig(provider=spec)).route("Write a two-line cold email to a new sales lead", clarify=False)
    assert res.status in ("ok", "healed", "degraded") and res.speech and res.next_options
    d = res.to_dict()
    json.dumps(d)
    # "degraded" is allowed (a small model may lose the format), but the provider itself must have answered.
    assert not any("failed to answer" in str(n) for n in d.get("notes") or []), d.get("output")


# Deeper checks of the Ollama adapter: these are what the nightly job relies on to catch a broken adapter.

@pytest.mark.integration
@pytest.mark.ollama
@pytest.mark.skipif(_skip_ollama(), reason="no Ollama server on OLLAMA_HOST")
def test_ollama_server_has_model():
    with urllib.request.urlopen(OLLAMA_HOST.rstrip("/") + "/api/tags", timeout=10) as r:
        names = [m["name"] for m in json.load(r)["models"]]
    wanted = OLLAMA_MODEL if ":" in OLLAMA_MODEL else OLLAMA_MODEL + ":latest"
    assert wanted in names, f"{wanted} not pulled; server has {names}"


@pytest.mark.integration
@pytest.mark.ollama
@pytest.mark.skipif(_skip_ollama(), reason="no Ollama server on OLLAMA_HOST")
def test_ollama_adapter_contract():
    p = make_provider("ollama:" + OLLAMA_MODEL)
    c = p.complete(MSGS, max_tokens=16)
    assert c.text.strip() and c.model and c.finish_reason
    assert c.usage.get("completion_tokens"), c.usage
    j = p.complete([{"role": "system", "content": "Reply only with a JSON object."},
                    {"role": "user", "content": 'Return {"ok": true}'}], max_tokens=32, json_mode=True)
    assert isinstance(json.loads(j.text), dict), j.text
    pieces = list(p.stream(MSGS, max_tokens=16))
    assert len(pieces) >= 1 and "".join(pieces).strip()
