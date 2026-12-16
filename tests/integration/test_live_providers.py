"""Live calls to real providers. Opt-in only: run with  pytest -m integration  (default runs exclude them).

Each test is skipped unless its credentials are in the environment (or Ollama answers on OLLAMA_HOST). CI runs these only
from the manual "Live providers" workflow, which is not part of the required checks.
"""

import json
import os
import urllib.request

import pytest

from skillab_router import Router, RouterConfig
from skillab_router.providers import make_provider

MSGS = [{"role": "system", "content": "Reply with the single word: pong"}, {"role": "user", "content": "ping"}]


def _ollama_up() -> bool:
    host = os.environ.get("OLLAMA_HOST", "http://localhost:11434")
    try:
        with urllib.request.urlopen(host.rstrip("/") + "/api/tags", timeout=2) as r:
            return r.status == 200
    except Exception:  # noqa: BLE001
        return False


CASES = [
    pytest.param("openai:" + os.environ.get("OPENAI_MODEL", "gpt-4o-mini"), marks=[pytest.mark.openai, pytest.mark.skipif(
        not os.environ.get("OPENAI_API_KEY"), reason="OPENAI_API_KEY not set")], id="openai"),
    pytest.param("anthropic:" + os.environ.get("ANTHROPIC_MODEL", "claude-3-5-haiku-latest"), marks=[pytest.mark.anthropic, pytest.mark.skipif(
        not os.environ.get("ANTHROPIC_API_KEY"), reason="ANTHROPIC_API_KEY not set")], id="anthropic"),
    pytest.param("ollama:" + os.environ.get("OLLAMA_MODEL", "llama3.1"), marks=[pytest.mark.ollama, pytest.mark.skipif(
        not _ollama_up(), reason="no Ollama server on OLLAMA_HOST")], id="ollama"),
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
    json.dumps(res.to_dict())
