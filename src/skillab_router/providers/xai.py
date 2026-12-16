"""xAI Grok: OpenAI-compatible chat completions at https://api.x.ai/v1."""

from __future__ import annotations

from .base import Capabilities, Setting, register_provider
from .openai import OpenAIProvider


@register_provider
class XAIProvider(OpenAIProvider):
    """Grok via xAI's OpenAI-compatible API. Request and response shapes come from openai_shape.

    The default model is only a starting point (it was the model docs.x.ai/docs/models listed on 2026-12-16). Pick another one
    with "xai:<model>" or "model" in the [providers.xai] config table.
    """

    name = "xai"
    aliases = ("grok",)
    description = "xAI Grok (OpenAI-compatible /v1/chat/completions)."
    default_model = "grok-4.7"
    settings = (
        Setting("api_key", ("XAI_API_KEY",), secret=True, required=True, help="From console.x.ai."),
        Setting("base_url", ("XAI_BASE_URL",), default="https://api.x.ai/v1"),
        Setting("temperature", ("XAI_TEMPERATURE",), default="0.2"),
    )
    capabilities = Capabilities(streaming=True, json_mode=True)

    def headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.config['api_key']}"}
