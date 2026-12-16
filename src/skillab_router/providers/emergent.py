"""Emergent (emergent.sh) Universal LLM Key, through Emergent's OpenAI-compatible (LiteLLM) proxy."""

from __future__ import annotations

from .base import Capabilities, ProviderError, Setting, register_provider
from .openai import OpenAIProvider
from .secrets import mask

KEY_PREFIX = "sk-emergent-"
DEFAULT_BASE_URL = "https://integrations.emergentagent.com/llm"


@register_provider
class EmergentProvider(OpenAIProvider):
    """One key for Claude, GPT and Gemini model families. The proxy routes each request by model name.

    - Keys start with "sk-emergent-" and are made in Emergent: Account Settings, then Universal API Key.
    - Emergent's docs say the exact proxy base URL is shown on that same settings page. Set it with EMERGENT_BASE_URL. The default
      is the URL Emergent's own emergentintegrations package uses.
    - Emergent's docs say using the key outside Emergent apps (this external proxy) needs a paid (Standard or Pro) plan.
    """

    name = "emergent"
    aliases = ("emergent-llm",)
    description = "Emergent Universal LLM Key via its OpenAI-compatible LiteLLM proxy (paid plan; models routed by name)."
    default_model = "gpt-4o-mini"
    settings = (
        Setting("api_key", ("EMERGENT_LLM_KEY",), secret=True, required=True, help="sk-emergent-... from Account Settings > Universal API Key."),
        Setting("base_url", ("EMERGENT_BASE_URL",), default=DEFAULT_BASE_URL, help="Copy the exact URL from your Emergent account settings."),
        Setting("temperature", ("EMERGENT_TEMPERATURE",), default="0.2"),
    )
    capabilities = Capabilities(streaming=True, json_mode=True)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        key = str(self.config["api_key"])
        if not key.startswith(KEY_PREFIX):
            raise ProviderError(f"emergent: api_key {mask(key)} does not look like a Universal LLM Key (keys start with '{KEY_PREFIX}')")

    def headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.config['api_key']}"}
