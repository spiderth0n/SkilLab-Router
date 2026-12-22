"""Model providers: one adapter file per provider, auto-registered.

Built in: fake (offline, default), openai (+ any OpenAI-compatible base_url), xai (Grok), gemini, emergent, ved (alias friday), anthropic, ollama, cloudflare.
Every module in this package whose name doesn't start with "_" is imported, and its @register_provider classes become
available as "<name>:<model>". Third-party packages can add providers through the "skillab_router.providers" entry-point
group. Settings and keys are resolved by credentials.CredentialStore (env, .env, keyring, user config file).
"""

from __future__ import annotations

import importlib
import importlib.metadata
import pkgutil
from typing import Any

from .base import (
    ALIASES,
    REGISTRY,
    Capabilities,
    Completion,
    ModelProvider,
    Provider,
    ProviderError,
    Setting,
    register_provider,
    resolve_name,
)
from .credentials import CredentialStore, config_path
from .secrets import mask, redact

_INTERNAL = {"base", "credentials", "secrets", "openai_shape"}
_loaded = False


def load_providers(entry_points: bool = True) -> dict[str, type[ModelProvider]]:
    global _loaded
    if not _loaded:
        for mod in pkgutil.iter_modules(__path__):
            if mod.name.startswith("_") or mod.name in _INTERNAL:
                continue
            importlib.import_module(f"{__name__}.{mod.name}")
        if entry_points:
            for ep in importlib.metadata.entry_points(group="skillab_router.providers"):
                try:
                    obj = ep.load()
                    if isinstance(obj, type) and issubclass(obj, ModelProvider) and obj.name not in REGISTRY:
                        register_provider(obj)
                except Exception:  # noqa: BLE001 - a broken plugin must not break the router
                    continue
        _loaded = True
    return dict(REGISTRY)


def get_provider_class(name: str) -> type[ModelProvider]:
    load_providers()
    key = resolve_name(name)
    if key not in REGISTRY:
        raise ProviderError(f"unknown provider {name!r}; available: {', '.join(sorted(REGISTRY))}")
    return REGISTRY[key]


def make_provider(spec: str | None = None, store: CredentialStore | None = None, transport: Any = None, **overrides: Any) -> ModelProvider:
    """Build a provider from "name[:model]" using locally stored settings.

    The spec comes from the argument, else SKILLAB_ROUTER_PROVIDER (env or .env), else [default] provider in the user
    config file, else "fake". Settings come from overrides, then the CredentialStore lookup order.
    """
    store = store or CredentialStore()
    spec = (spec or store.default_provider() or "fake").strip()
    kind, _, rest = spec.partition(":")
    cls = get_provider_class(kind)
    settings = {**store.resolve(cls), **{k: v for k, v in overrides.items() if v is not None}}
    if hasattr(cls, "from_spec"):
        return cls.from_spec(rest, settings, transport=transport)
    model = rest or settings.pop("model", None)
    settings.pop("model", None)
    return cls(model=model, transport=transport, **settings)


load_providers()
from .fake import FAULTS, FakeProvider  # noqa: E402

__all__ = ["ALIASES", "FAULTS", "REGISTRY", "Capabilities", "Completion", "CredentialStore", "FakeProvider", "ModelProvider",
           "Provider", "ProviderError", "Setting", "config_path", "get_provider_class", "load_providers", "make_provider", "mask",
           "redact", "register_provider"]
