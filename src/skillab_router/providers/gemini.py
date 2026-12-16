"""Google Gemini: the native Generative Language API (generateContent), or its OpenAI-compatible endpoint (mode=openai)."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

from .base import Capabilities, Completion, ModelProvider, Setting, register_provider
from .openai_shape import chat_body, parse_chat, stream_chunks

FINISH = {"STOP": "stop", "MAX_TOKENS": "length", "SAFETY": "content_filter", "RECITATION": "content_filter"}


@register_provider
class GeminiProvider(ModelProvider):
    """mode=native: POST {base_url}/models/{model}:generateContent with an x-goog-api-key header (the key never goes in the URL).
    System messages become systemInstruction; roles map to user/model.
    mode=openai: POST {base_url}/openai/chat/completions with a Bearer key.

    The default model is only a starting point (a small model listed on ai.google.dev/gemini-api/docs/models on 2026-12-16).
    Choose another with "gemini:<model>".
    """

    name = "gemini"
    aliases = ("google",)
    description = "Google Gemini (native generateContent, or OpenAI-compatible with mode=openai)."
    default_model = "gemini-3.5-flash-lite"
    settings = (
        Setting("api_key", ("GEMINI_API_KEY", "GOOGLE_API_KEY"), secret=True, required=True, help="From aistudio.google.com/apikey."),
        Setting("mode", ("GEMINI_MODE",), default="native", help="native or openai"),
        Setting("base_url", ("GEMINI_BASE_URL",), default="https://generativelanguage.googleapis.com/v1beta"),
        Setting("temperature", ("GEMINI_TEMPERATURE",), default="0.2"),
    )
    capabilities = Capabilities(streaming=True, json_mode=True, max_context=1_000_000)

    def __init__(self, *args: Any, **kwargs: Any):
        super().__init__(*args, **kwargs)
        if self.config["mode"] not in ("native", "openai"):
            raise self._fail(f"mode must be 'native' or 'openai', not {self.config['mode']!r}")

    @property
    def base_url(self) -> str:
        return str(self.config["base_url"]).rstrip("/")

    def _temperature(self) -> float | None:
        t = self.config.get("temperature")
        return float(t) if t not in (None, "") else None

    def _model_path(self) -> str:
        return self.model if self.model.startswith(("models/", "tunedModels/")) else f"models/{self.model}"

    def native_body(self, messages: list[dict], max_tokens: int, json_mode: bool = False) -> dict[str, Any]:
        system = "\n\n".join(m["content"] for m in messages if m["role"] == "system")
        contents = [{"role": "model" if m["role"] == "assistant" else "user", "parts": [{"text": m["content"]}]}
                    for m in messages if m["role"] in ("user", "assistant")]
        gen: dict[str, Any] = {"maxOutputTokens": max_tokens}
        if self._temperature() is not None:
            gen["temperature"] = self._temperature()
        if json_mode:
            gen["responseMimeType"] = "application/json"
        body: dict[str, Any] = {"contents": contents, "generationConfig": gen}
        if system:
            body["systemInstruction"] = {"parts": [{"text": system}]}
        return body

    @staticmethod
    def _text(data: dict[str, Any]) -> tuple[str, str] | None:
        try:
            cand = data["candidates"][0]
        except (KeyError, IndexError, TypeError):
            return None
        parts = ((cand.get("content") or {}).get("parts")) or []
        text = "".join(p.get("text", "") for p in parts if isinstance(p, dict) and not p.get("thought"))
        return text, FINISH.get(cand.get("finishReason") or "STOP", str(cand.get("finishReason", "stop")).lower())

    def complete(self, messages: list[dict], max_tokens: int = 1200, json_mode: bool = False) -> Completion:
        key = str(self.config["api_key"])
        if self.config["mode"] == "openai":
            data = self.post_json(f"{self.base_url}/openai/chat/completions", {"Authorization": f"Bearer {key}"},
                                  chat_body(self.model, messages, max_tokens, json_mode, self._temperature()))
            c = parse_chat(data, self.model)
            if c is None:
                raise self._fail(f"unexpected response: {str(data)[:200]}")
            return c
        data = self.post_json(f"{self.base_url}/{self._model_path()}:generateContent", {"x-goog-api-key": key},
                              self.native_body(messages, max_tokens, json_mode))
        got = self._text(data)
        if got is None:
            block = (data.get("promptFeedback") or {}).get("blockReason") if isinstance(data, dict) else None
            raise self._fail(f"blocked by safety filter ({block})" if block else f"unexpected response: {str(data)[:200]}")
        return Completion(text=got[0], finish_reason=got[1], model=data.get("modelVersion", self.model), usage=data.get("usageMetadata") or {})

    def stream(self, messages: list[dict], max_tokens: int = 1200) -> Iterator[str]:
        key = str(self.config["api_key"])
        if self.config["mode"] == "openai":
            lines = self.stream_lines(f"{self.base_url}/openai/chat/completions", {"Authorization": f"Bearer {key}"},
                                      chat_body(self.model, messages, max_tokens, False, self._temperature(), stream=True))
            yield from stream_chunks(self.sse_data(lines))
            return
        url = f"{self.base_url}/{self._model_path()}:streamGenerateContent?alt=sse"
        for ev in self.sse_data(self.stream_lines(url, {"x-goog-api-key": key}, self.native_body(messages, max_tokens))):
            got = self._text(ev)
            if got and got[0]:
                yield got[0]
