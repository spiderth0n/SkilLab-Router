"""Cloudflare Workers AI: the native /accounts/{account_id}/ai/run/{model} endpoint, or its OpenAI-compatible endpoint.

    cloudflare:@cf/meta/llama-3.1-8b-instruct      CLOUDFLARE_ACCOUNT_ID + CLOUDFLARE_API_TOKEN
    CLOUDFLARE_AI_MODE=openai                      use /accounts/{id}/ai/v1/chat/completions instead
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from typing import Any

from .base import Capabilities, Completion, ModelProvider, Setting, register_provider
from .openai_shape import chat_body, parse_chat, stream_chunks


@register_provider
class CloudflareProvider(ModelProvider):
    name = "cloudflare"
    aliases = ("workers-ai", "cf")
    description = "Cloudflare Workers AI (native run endpoint, or OpenAI-compatible with mode=openai)."
    default_model = "@cf/meta/llama-3.1-8b-instruct"
    settings = (
        Setting("account_id", ("CLOUDFLARE_ACCOUNT_ID",), required=True),
        Setting("api_token", ("CLOUDFLARE_API_TOKEN",), secret=True, required=True),
        Setting("mode", ("CLOUDFLARE_AI_MODE",), default="native", help="native or openai"),
        Setting("base_url", ("CLOUDFLARE_API_BASE",), default="https://api.cloudflare.com/client/v4"),
    )
    capabilities = Capabilities(streaming=True, json_mode=False)

    def headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.config['api_token']}"}

    @property
    def account_url(self) -> str:
        return f"{str(self.config['base_url']).rstrip('/')}/accounts/{self.config['account_id']}/ai"

    @property
    def openai_mode(self) -> bool:
        return str(self.config.get("mode") or "native").lower() == "openai"

    def complete(self, messages: list[dict], max_tokens: int = 1200, json_mode: bool = False) -> Completion:
        if self.openai_mode:
            data = self.post_json(f"{self.account_url}/v1/chat/completions", self.headers(),
                                  chat_body(self.model, messages, max_tokens, json_mode, None))
            c = parse_chat(data, self.model)
            if c is None:
                raise self._fail(f"unexpected response: {str(data)[:200]}")
            return c
        data = self.post_json(f"{self.account_url}/run/{self.model}", self.headers(), {"messages": messages, "max_tokens": max_tokens})
        if not data.get("success", True):
            raise self._fail("Workers AI error: " + "; ".join(str(e.get("message", e)) for e in data.get("errors") or []))
        result = data.get("result") or {}
        text = result.get("response")
        if text is None:
            raise self._fail(f"unexpected response: {str(data)[:200]}")
        if not isinstance(text, str):
            text = json.dumps(text)
        return Completion(text=text, model=self.model, usage=result.get("usage") or {})

    def stream(self, messages: list[dict], max_tokens: int = 1200) -> Iterator[str]:
        if self.openai_mode:
            lines = self.stream_lines(f"{self.account_url}/v1/chat/completions", self.headers(),
                                      chat_body(self.model, messages, max_tokens, False, None, stream=True))
            yield from stream_chunks(self.sse_data(lines))
            return
        body: dict[str, Any] = {"messages": messages, "max_tokens": max_tokens, "stream": True}
        for ev in self.sse_data(self.stream_lines(f"{self.account_url}/run/{self.model}", self.headers(), body)):
            piece = ev.get("response")
            if piece:
                yield piece
