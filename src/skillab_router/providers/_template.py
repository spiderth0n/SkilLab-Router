"""TEMPLATE: copy this file to providers/<yourname>.py and edit. Files starting with "_" are not loaded.

That is all it takes: the module is imported automatically, @register_provider makes "yourname:<model>" work
everywhere (library, CLI --provider, SKILLAB_ROUTER_PROVIDER, config.toml), and "skillab-router providers set
yourname api_key" stores the key locally. A third-party package can do the same through the
"skillab_router.providers" entry-point group (see docs/providers.md).
"""

from __future__ import annotations

from .base import Capabilities, Completion, ModelProvider, Setting, register_provider


@register_provider
class ExampleProvider(ModelProvider):
    name = "example"                       # used as "example:<model>"
    aliases = ("ex",)
    description = "One-line description shown by 'skillab-router providers list'."
    default_model = "example-small"
    settings = (
        Setting("api_key", ("EXAMPLE_API_KEY",), secret=True, required=True),
        Setting("base_url", ("EXAMPLE_BASE_URL",), default="https://api.example.com/v1"),
    )
    capabilities = Capabilities(streaming=False, json_mode=False)

    def complete(self, messages: list[dict], max_tokens: int = 1200, json_mode: bool = False) -> Completion:
        data = self.post_json(f"{self.config['base_url']}/generate", {"Authorization": f"Bearer {self.config['api_key']}"},
                              {"model": self.model, "messages": messages, "max_tokens": max_tokens})
        return Completion(text=data.get("text", ""), model=self.model)
