"""Anthropic Messages API."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

from .base import Capabilities, Completion, ModelProvider, Setting, register_provider


@register_provider
class AnthropicProvider(ModelProvider):
    name = "anthropic"
    aliases = ("claude",)
    description = "Anthropic's Messages API."
    default_model = "claude-sonnet-4-5"
    settings = (
        Setting("api_key", ("ANTHROPIC_API_KEY",), secret=True, required=True),
        Setting("base_url", ("ANTHROPIC_BASE_URL",), default="https://api.anthropic.com/v1"),
        Setting("version", (), default="2023-06-01"),
    )
    capabilities = Capabilities(streaming=True, json_mode=False, max_context=200_000)

    def headers(self) -> dict[str, str]:
        return {"x-api-key": str(self.config["api_key"]), "anthropic-version": str(self.config["version"])}

    def body(self, messages: list[dict], max_tokens: int, stream: bool = False) -> dict[str, Any]:
        system = "\n\n".join(m["content"] for m in messages if m["role"] == "system")
        rest = [{"role": m["role"], "content": m["content"]} for m in messages if m["role"] in ("user", "assistant")]
        body: dict[str, Any] = {"model": self.model, "max_tokens": max_tokens, "messages": rest}
        if system:
            body["system"] = system
        if stream:
            body["stream"] = True
        return body

    def complete(self, messages: list[dict], max_tokens: int = 1200, json_mode: bool = False) -> Completion:
        url = str(self.config["base_url"]).rstrip("/") + "/messages"
        data = self.post_json(url, self.headers(), self.body(messages, max_tokens))
        try:
            text = "".join(b.get("text", "") for b in data["content"] if b.get("type") == "text")
        except (KeyError, TypeError, AttributeError):
            raise self._fail(f"unexpected response: {str(data)[:200]}") from None
        reason = {"max_tokens": "length", "end_turn": "stop"}.get(data.get("stop_reason", ""), data.get("stop_reason") or "stop")
        return Completion(text=text, finish_reason=reason, model=data.get("model", self.model), usage=data.get("usage") or {})

    def stream(self, messages: list[dict], max_tokens: int = 1200) -> Iterator[str]:
        url = str(self.config["base_url"]).rstrip("/") + "/messages"
        for ev in self.sse_data(self.stream_lines(url, self.headers(), self.body(messages, max_tokens, stream=True))):
            if ev.get("type") == "content_block_delta":
                piece = (ev.get("delta") or {}).get("text")
                if piece:
                    yield piece
