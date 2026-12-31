"""Model providers: one adapter file per provider, auto-registered.

Built in: ollama (local, preferred auto-default when reachable), openai (+ any OpenAI-compatible base_url), xai (Grok),
gemini, emergent, ved (alias friday), anthropic, cloudflare, and fake (offline fallback & tests).
Every module in this package whose name doesn't start with "_" is imported, and its @register_provider classes become
available as "<name>:<model>". Third-party packages can add providers through the "skillab_router.providers" entry-point
group. Settings and keys are resolved by credentials.CredentialStore (env, session, .env, keyring, user config file).
"""

from __future__ import annotations

import importlib
import importlib.metadata
import pkgutil
from typing import Any

import httpx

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

PREFERRED_OLLAMA_MODELS: tuple[str, ...] = (
    "qwen2.5:1.5b",
    "llama3.2:1b",
    "qwen2.5:0.5b",
    "llama3.2",
    "qwen2.5",
    "llama3.1",
)
AUTO_PROVIDER_ORDER: tuple[str, ...] = ("openai", "anthropic", "xai", "gemini", "emergent", "cloudflare", "ved")
FAKE_FALLBACK_WARNING = (
    "No real model is configured and local Ollama is not reachable, so I'm running on the offline fake model "
    "(answers are simulated placeholders, not real AI output)."
)
FAKE_FALLBACK_NEXT_OPTIONS: list[str] = [
    "Start Ollama locally with a small model (e.g. `ollama run qwen2.5:1.5b`).",
    "Configure a real provider for this session (`skillab-router providers set openai api_key`).",
    "Pass `--provider fake` or `SKILLAB_ROUTER_PROVIDER=fake` for intentional offline test runs.",
]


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


def probe_ollama(host: str | None = None, timeout: float = 0.5, transport: Any = None) -> str | None:
    """Return a ready local Ollama model name if Ollama is reachable, else None."""
    base = (host or "http://localhost:11434").rstrip("/")
    if not base.startswith(("http://", "https://")):
        base = "http://" + base
    try:
        with httpx.Client(timeout=timeout, transport=transport) as client:
            r = client.get(f"{base}/api/tags")
        if r.status_code != 200:
            return None
        data = r.json()
    except Exception:  # noqa: BLE001 - unreachable local Ollama is normal
        return None
    names = [str(m.get("name") or m.get("model") or "").strip() for m in (data.get("models") or []) if isinstance(m, dict)]
    names = [n for n in names if n]
    if not names:
        return None
    for pref in PREFERRED_OLLAMA_MODELS:
        for n in names:
            if n == pref or n.startswith(pref + ":"):
                return n
    return names[0]


def find_configured_provider(store: CredentialStore) -> str | None:
    """Return the first real (non-fake, non-ollama) provider whose required settings are present."""
    load_providers()
    for name in AUTO_PROVIDER_ORDER:
        cls = REGISTRY.get(name)
        if cls is None:
            continue
        req = [s for s in cls.settings if s.required]
        if req:
            if all(store.lookup(cls.name, s)[1] != "missing" for s in req):
                return cls.name
        else:
            secrets = [s for s in cls.settings if s.secret]
            if secrets and any(store.lookup(cls.name, s)[1] != "missing" for s in secrets):
                return cls.name
    return None


def _build_from_spec(spec: str, store: CredentialStore, transport: Any, overrides: dict[str, Any]) -> ModelProvider:
    kind, _, rest = spec.partition(":")
    cls = get_provider_class(kind)
    settings = {**store.resolve(cls), **{k: v for k, v in overrides.items() if v is not None}}
    if hasattr(cls, "from_spec"):
        return cls.from_spec(rest, settings, transport=transport)
    model = rest or settings.pop("model", None)
    settings.pop("model", None)
    return cls(model=model, transport=transport, **settings)


def make_provider(spec: str | None = None, store: CredentialStore | None = None, transport: Any = None,
                  ollama_transport: Any = None, **overrides: Any) -> ModelProvider:
    """Build a provider from "name[:model]" or auto-select a real model.

    Resolution order:
      1. Explicit `spec` (unless "auto")
      2. `SKILLAB_ROUTER_PROVIDER` (env, session, .env) or `[default] provider` in config (unless "auto")
      3. Local Ollama if reachable with an installed model (prefers small models such as qwen2.5:1.5b)
      4. First configured real provider in CredentialStore
      5. Offline `fake` fallback with a conversational warning and next options
    """
    store = store or CredentialStore()
    explicit = (spec or "").strip()
    if explicit and explicit.lower() != "auto":
        prov = _build_from_spec(explicit, store, transport, overrides)
        prov.selection_source = "explicit"
        return prov

    configured_default = (store.default_provider() or "").strip()
    if configured_default and configured_default.lower() != "auto":
        prov = _build_from_spec(configured_default, store, transport, overrides)
        prov.selection_source = "configured_default"
        return prov

    # Auto-select: 1) reachable local Ollama
    ollama_cls = get_provider_class("ollama")
    ollama_host = overrides.get("host") or store.lookup("ollama", ollama_cls.settings[0])[0] or "http://localhost:11434"
    ollama_model = probe_ollama(ollama_host, transport=ollama_transport)
    if ollama_model:
        prov = _build_from_spec(f"ollama:{ollama_model}", store, transport, overrides)
        prov.selection_source = "auto:ollama"
        return prov

    # Auto-select: 2) user-configured real provider
    ready_name = find_configured_provider(store)
    if ready_name:
        prov = _build_from_spec(ready_name, store, transport, overrides)
        prov.selection_source = f"auto:configured:{ready_name}"
        return prov

    # Auto-select: 3) offline fake fallback with conversational warning
    prov = _build_from_spec("fake", store, transport, overrides)
    prov.selection_source = "auto:fake_fallback"
    prov.fallback_warning = FAKE_FALLBACK_WARNING
    prov.fallback_next_options = list(FAKE_FALLBACK_NEXT_OPTIONS)
    return prov


load_providers()
from .fake import FAULTS, FakeProvider  # noqa: E402

__all__ = ["ALIASES", "AUTO_PROVIDER_ORDER", "FAKE_FALLBACK_NEXT_OPTIONS", "FAKE_FALLBACK_WARNING", "FAULTS",
           "PREFERRED_OLLAMA_MODELS", "REGISTRY", "Capabilities", "Completion", "CredentialStore", "FakeProvider",
           "ModelProvider", "Provider", "ProviderError", "Setting", "config_path", "find_configured_provider",
           "get_provider_class", "load_providers", "make_provider", "mask", "probe_ollama", "redact", "register_provider"]
