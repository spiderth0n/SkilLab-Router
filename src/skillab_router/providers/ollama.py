"""Ollama's native /api/chat (local models, no key)."""

from __future__ import annotations

import json
from collections.abc import Iterator
from typing import Any

from .base import Capabilities, Completion, ModelProvider, Setting, register_provider


@register_provider
class OllamaProvider(ModelProvider):
    name = "ollama"
    aliases = ("llama", "local")
    description = "A local Ollama server."
    default_model = "llama3.1"
    settings = (Setting("host", ("OLLAMA_HOST",), default="http://localhost:11434"),)
    capabilities = Capabilities(streaming=True, json_mode=True, requires_key=False, local=True)

    def body(self, messages: list[dict], max_tokens: int, json_mode: bool, stream: bool) -> dict[str, Any]:
        body: dict[str, Any] = {"model": self.model, "messages": messages, "stream": stream, "options": {"num_predict": max_tokens}}
        if json_mode:
            body["format"] = "json"
        return body

    @property
    def url(self) -> str:
        host = str(self.config["host"]).rstrip("/")
        if not host.startswith(("http://", "https://")):
            host = "http://" + host
        return host + "/api/chat"

    def complete(self, messages: list[dict], max_tokens: int = 1200, json_mode: bool = False) -> Completion:
        data = self.post_json(self.url, {}, self.body(messages, max_tokens, json_mode, False))
        try:
            text = data["message"]["content"]
        except (KeyError, TypeError):
            raise self._fail(f"unexpected response: {str(data)[:200]}") from None
        return Completion(text=text, finish_reason=data.get("done_reason") or "stop", model=data.get("model", self.model),
                          usage={"prompt_tokens": data.get("prompt_eval_count"), "completion_tokens": data.get("eval_count")})

    def stream(self, messages: list[dict], max_tokens: int = 1200) -> Iterator[str]:
        for line in self.stream_lines(self.url, {}, self.body(messages, max_tokens, False, True)):
            if not line.strip():
                continue
            try:
                piece = (json.loads(line).get("message") or {}).get("content")
            except json.JSONDecodeError:
                continue
            if piece:
                yield piece
