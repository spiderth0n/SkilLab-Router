"""Optional sandboxed runtimes for skill execution, behind the provider layer.

By default a skill call runs in-process on the configured provider (unchanged behaviour). A skill opts in with
"runtime: firecracker" (or "sandbox: true") in its skill.yaml/manifest entry, or a caller asks for it per request
(route(..., runtime="firecracker"), CLI --sandbox/--runtime, API/MCP "runtime"). The call then goes through a
SandboxedProvider that hands it to the runtime, e.g. SkilLab-Firecracker's throwaway microVM.

Runtimes: "firecracker" (pip install "skillab-router[firecracker]", Linux + /dev/kvm), "firebox" (SkilLab-Firebox, see
firebox_runtime.py) and "fake" (in-process, for tests).
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from .providers import Completion, ProviderError

LOCAL = ("", "local", "none")


class FakeRuntime:
    """Runs the call in-process and records it. For tests and demos without KVM."""

    name = "fake"
    accepts_profile = True

    def __init__(self) -> None:
        self.runs: list[dict[str, Any]] = []

    def complete(self, provider: Any, messages: list[dict], max_tokens: int = 1200, json_mode: bool = False,
                 profile: dict[str, Any] | None = None) -> Completion:
        comp = provider.complete(messages, max_tokens=max_tokens, json_mode=json_mode)
        self.runs.append({"provider": getattr(provider, "name", ""), "messages": messages, "profile": profile})
        comp.usage = {**(comp.usage or {}), "sandbox": {"runtime": self.name, "run": len(self.runs)}}
        return comp


def _firecracker() -> Any:
    try:
        from skillab_firecracker.router_backend import FirecrackerRuntime
    except ImportError as exc:
        raise ProviderError("runtime 'firecracker' needs SkilLab-Firecracker: pip install \"skillab-router[firecracker]\" "
                            "(Linux with /dev/kvm; check with 'skillab-firecracker doctor')") from exc
    return FirecrackerRuntime()


def _firebox() -> Any:
    from .firebox_runtime import make_firebox_runtime  # SkilLab-Firebox (pyro); independent of "firecracker"
    return make_firebox_runtime()


_FACTORIES: dict[str, Callable[[], Any]] = {"fake": FakeRuntime, "firecracker": _firecracker, "firebox": _firebox}
_INSTANCES: dict[str, Any] = {}


def register_runtime(name: str, factory: Callable[[], Any]) -> None:
    _FACTORIES[name] = factory
    _INSTANCES.pop(name, None)


def get_runtime(name: str) -> Any:
    if name not in _FACTORIES:
        raise ProviderError(f"unknown runtime {name!r} (available: local, {', '.join(sorted(_FACTORIES))})")
    if name not in _INSTANCES:
        _INSTANCES[name] = _FACTORIES[name]()
    return _INSTANCES[name]


class SandboxedProvider:
    """Wraps a provider so complete() runs inside a runtime. Same interface as a provider."""

    def __init__(self, inner: Any, runtime: Any, profile: dict[str, Any] | None = None):
        # the style-twin profile goes along only to runtimes that say they can place it in the VM
        self.inner, self.runtime = inner, runtime
        self.extra = {"profile": profile} if profile and getattr(runtime, "accepts_profile", False) else {}
        self.name = getattr(inner, "name", "provider")
        self.model = getattr(inner, "model", "")

    def complete(self, messages: list[dict], max_tokens: int = 1200, json_mode: bool = False) -> Completion:
        return self.runtime.complete(self.inner, messages, max_tokens=max_tokens, json_mode=json_mode, **self.extra)

    chat = complete


def provider_for(provider: Any, runtime: str | None, profile: dict[str, Any] | None = None) -> Any:
    if (runtime or "") in LOCAL:
        return provider
    watched = hasattr(provider, "through")      # a WatchedProvider keeps its checks on this side of the sandbox
    boxed = SandboxedProvider(provider.inner if watched else provider, get_runtime(runtime or ""), profile)
    return provider.through(boxed) if watched else boxed
