"""OpenAI and any OpenAI-compatible /v1/chat/completions API (base_url), plus the xAI and Friday presets."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

from .base import Capabilities, Completion, ModelProvider, Setting, register_provider
from .openai_shape import chat_body, parse_chat, stream_chunks


@register_provider
class OpenAIProvider(ModelProvider):
    name = "openai"
    aliases = ("gpt", "chatgpt", "openai-compat")
    description = "OpenAI, or any OpenAI-compatible API via base_url (vLLM, LM Studio, OpenRouter, Ollama's /v1...)."
    default_model = "gpt-4o-mini"
    settings = (
        Setting("api_key", ("OPENAI_API_KEY",), secret=True, help="Not needed for local OpenAI-compatible servers."),
        Setting("base_url", ("OPENAI_BASE_URL",), default="https://api.openai.com/v1"),
        Setting("temperature", ("OPENAI_TEMPERATURE",), default="0.2"),
    )
    capabilities = Capabilities(streaming=True, json_mode=True)

    @classmethod
    def from_spec(cls, rest: str, settings: dict[str, Any], transport: Any = None) -> OpenAIProvider:
        model, _, base = (rest or "").partition("@")
        if base:
            settings = {**settings, "base_url": base}
        return cls(model=model or settings.pop("model", None), transport=transport, **{k: v for k, v in settings.items() if k != "model"})

    @property
    def base_url(self) -> str:
        return str(self.config["base_url"]).rstrip("/")

    def headers(self) -> dict[str, str]:
        key = self.config.get("api_key")
        if not key and "api.openai.com" in self.base_url:
            raise self._fail("api_key is not set (OPENAI_API_KEY or 'skillab-router providers set openai api_key')")
        return {"Authorization": f"Bearer {key}"} if key else {}

    def _temperature(self) -> float | None:
        t = self.config.get("temperature")
        return float(t) if t not in (None, "") else None

    def complete(self, messages: list[dict], max_tokens: int = 1200, json_mode: bool = False) -> Completion:
        data = self.post_json(f"{self.base_url}/chat/completions", self.headers(),
                              chat_body(self.model, messages, max_tokens, json_mode, self._temperature()))
        c = parse_chat(data, self.model)
        if c is None:
            raise self._fail(f"unexpected response: {str(data)[:200]}")
        return c

    def stream(self, messages: list[dict], max_tokens: int = 1200) -> Iterator[str]:
        lines = self.stream_lines(f"{self.base_url}/chat/completions", self.headers(),
                                  chat_body(self.model, messages, max_tokens, False, self._temperature(), stream=True))
        yield from stream_chunks(self.sse_data(lines))


@register_provider
class XAIProvider(OpenAIProvider):
    name = "xai"
    aliases = ("grok",)
    description = "xAI's OpenAI-compatible API."
    default_model = "grok-3-mini"
    settings = (
        Setting("api_key", ("XAI_API_KEY",), secret=True, required=True),
        Setting("base_url", ("XAI_BASE_URL",), default="https://api.x.ai/v1"),
        Setting("temperature", (), default="0.2"),
    )


@register_provider
class FridayProvider(OpenAIProvider):
    name = "friday"
    aliases = ()
    description = "The Friday voice assistant's OpenAI-compatible server (its local model)."
    default_model = "qwen3.5:2b"
    settings = (
        Setting("api_key", ("FRIDAY_API_KEY",), secret=True, help="The FRIDAY_API_KEY that './friday up' writes to Friday's .env."),
        Setting("base_url", ("FRIDAY_URL",), default="http://localhost:8000/v1"),
        Setting("temperature", (), default="0.2"),
    )
    capabilities = Capabilities(streaming=True, json_mode=False, local=True, requires_key=False)
