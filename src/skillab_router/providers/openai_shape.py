"""Shared helpers for the OpenAI chat-completions wire format (used by the OpenAI and Cloudflare adapters)."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

from .base import Completion


def chat_body(model: str, messages: list[dict], max_tokens: int, json_mode: bool, temperature: float | None = 0.2,
              stream: bool = False) -> dict[str, Any]:
    body: dict[str, Any] = {"model": model, "messages": messages, "max_tokens": max_tokens}
    if temperature is not None:
        body["temperature"] = temperature
    if json_mode:
        body["response_format"] = {"type": "json_object"}
    if stream:
        body["stream"] = True
    return body


def parse_chat(data: dict[str, Any], model: str) -> Completion | None:
    try:
        choice = data["choices"][0]
        return Completion(text=choice["message"].get("content") or "", finish_reason=choice.get("finish_reason") or "stop",
                          model=data.get("model", model), usage=data.get("usage") or {})
    except (KeyError, IndexError, TypeError, AttributeError):
        return None


def stream_chunks(events: Iterator[dict[str, Any]]) -> Iterator[str]:
    for ev in events:
        for ch in ev.get("choices") or []:
            piece = (ch.get("delta") or {}).get("content")
            if piece:
                yield piece
