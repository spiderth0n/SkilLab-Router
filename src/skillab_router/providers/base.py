"""The unified provider interface every model adapter implements.

A provider is one class in one file under skillab_router/providers/. Decorate it with @register_provider and it is
picked up automatically (see providers/__init__.py and docs/providers.md for the one-file template).
"""

from __future__ import annotations

import json
from abc import ABC, abstractmethod
from collections.abc import Callable, Iterator
from dataclasses import asdict, dataclass, field
from typing import Any, ClassVar

import httpx

from .secrets import redact


class ProviderError(RuntimeError):
    """A provider could not be created or a model call failed. Messages never contain secrets."""


@dataclass
class Completion:
    text: str
    finish_reason: str = "stop"
    model: str = ""
    usage: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class Capabilities:
    chat: bool = True
    streaming: bool = False
    json_mode: bool = False
    offline: bool = False
    requires_key: bool = True
    local: bool = False
    max_context: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class Setting:
    """One configurable value of a provider: where it comes from and whether it is secret."""

    name: str
    env: tuple[str, ...] = ()
    secret: bool = False
    required: bool = False
    default: str | None = None
    help: str = ""


class ModelProvider(ABC):
    """chat/complete, optional streaming and capability info. Subclasses set the class attributes below."""

    name: ClassVar[str] = "provider"
    aliases: ClassVar[tuple[str, ...]] = ()
    description: ClassVar[str] = ""
    default_model: ClassVar[str] = ""
    settings: ClassVar[tuple[Setting, ...]] = ()
    capabilities: ClassVar[Capabilities] = Capabilities()
    timeout: float = 120.0

    def __init__(self, model: str | None = None, transport: httpx.BaseTransport | None = None, **config: Any):
        self.model = model or config.pop("model", None) or self.default_model
        self.config = {s.name: config.get(s.name, s.default) for s in self.settings}
        extra = set(config) - {s.name for s in self.settings}
        if extra:
            raise ProviderError(f"{self.name}: unknown setting(s) {', '.join(sorted(extra))}")
        missing = [s.name for s in self.settings if s.required and not self.config.get(s.name)]
        if missing:
            hint = "; ".join(f"{m}: set {' or '.join(self._setting(m).env) or m} or run 'skillab-router providers set {self.name} {m}'" for m in missing)
            raise ProviderError(f"{self.name} is missing {', '.join(missing)} ({hint})")
        self._transport = transport
        self.selection_source: str | None = None
        self.fallback_warning: str | None = None
        self.fallback_next_options: list[str] = []

    # ------------------------------------------------------------------ the interface

    @abstractmethod
    def complete(self, messages: list[dict], max_tokens: int = 1200, json_mode: bool = False) -> Completion:
        """One chat completion. messages are {"role": "system"|"user"|"assistant", "content": str}."""

    def stream(self, messages: list[dict], max_tokens: int = 1200) -> Iterator[str]:
        """Yield text chunks. The default yields the whole completion at once."""
        yield self.complete(messages, max_tokens=max_tokens).text

    def chat(self, messages: list[dict], max_tokens: int = 1200, json_mode: bool = False) -> Completion:
        """Alias of complete()."""
        return self.complete(messages, max_tokens=max_tokens, json_mode=json_mode)

    # ------------------------------------------------------------------ helpers for adapters

    @property
    def offline(self) -> bool:
        return self.capabilities.offline

    def describe(self) -> dict[str, Any]:
        info: dict[str, Any] = {"name": self.name, "model": self.model, "offline": self.capabilities.offline,
                                "capabilities": self.capabilities.to_dict()}
        if self.selection_source:
            info["selection_source"] = self.selection_source
        if self.fallback_warning:
            info["warning"] = self.fallback_warning
            info["next_options"] = list(self.fallback_next_options)
        return info

    def secrets(self) -> list[str]:
        return [str(self.config[s.name]) for s in self.settings if s.secret and self.config.get(s.name)]

    def _setting(self, name: str) -> Setting:
        return next(s for s in self.settings if s.name == name)

    def __repr__(self) -> str:
        shown = {k: ("***" if self._setting(k).secret and v else v) for k, v in self.config.items()}
        return f"<{type(self).__name__} model={self.model!r} config={shown}>"

    def client(self) -> httpx.Client:
        return httpx.Client(transport=self._transport, timeout=self.timeout)

    def _fail(self, message: str) -> ProviderError:
        return ProviderError(redact(f"{self.name}: {message}", self.secrets()))

    def post_json(self, url: str, headers: dict[str, str], body: dict[str, Any]) -> dict[str, Any]:
        try:
            with self.client() as c:
                r = c.post(url, json=body, headers=headers)
        except httpx.HTTPError as exc:
            raise self._fail(f"cannot reach {url}: {type(exc).__name__}: {exc}") from None
        if r.status_code >= 400:
            raise self._fail(f"HTTP {r.status_code} from {url}: {r.text[:300]}")
        try:
            return r.json()
        except json.JSONDecodeError:
            raise self._fail(f"non-JSON reply from {url}: {r.text[:200]}") from None

    def stream_lines(self, url: str, headers: dict[str, str], body: dict[str, Any]) -> Iterator[str]:
        try:
            with self.client() as c, c.stream("POST", url, json=body, headers=headers) as r:
                if r.status_code >= 400:
                    r.read()
                    raise self._fail(f"HTTP {r.status_code} from {url}: {r.text[:300]}")
                yield from r.iter_lines()
        except httpx.HTTPError as exc:
            raise self._fail(f"cannot reach {url}: {type(exc).__name__}: {exc}") from None

    @staticmethod
    def sse_data(lines: Iterator[str]) -> Iterator[dict[str, Any]]:
        for line in lines:
            if not line.startswith("data:"):
                continue
            payload = line[5:].strip()
            if not payload or payload == "[DONE]":
                continue
            try:
                yield json.loads(payload)
            except json.JSONDecodeError:
                continue


# backwards-compatible name
Provider = ModelProvider

REGISTRY: dict[str, type[ModelProvider]] = {}
ALIASES: dict[str, str] = {}


def register_provider(cls: type[ModelProvider]) -> type[ModelProvider]:
    """Class decorator: make a provider available as name[:model] (and under its aliases)."""
    REGISTRY[cls.name] = cls
    for a in cls.aliases:
        ALIASES[a] = cls.name
    return cls


def resolve_name(name: str) -> str:
    n = name.lower()
    return ALIASES.get(n, n)


ProviderFactory = Callable[..., ModelProvider]
