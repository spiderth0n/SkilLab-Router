"""runtime: firebox -- SkilLab-Firebox behind the provider layer.

SkilLab-Firebox (https://github.com/spiderth0n/SkilLab-Firebox, adapted from danievanzyl/pyro) boots one Firecracker
microVM per skill call through pyro's Python SDK, runs MalSkill inside the guest, keeps provider keys on the host
(the guest reaches the model only through a host-side secret proxy) and destroys the VM when the call ends.

Opt in per skill (skill.yaml "runtime: firebox") or per request (--runtime firebox, API/MCP "runtime": "firebox").
Independent of the "firecracker" runtime (SkilLab-Firecracker): either, both or neither can be installed.
Install: pip install "skillab-router[firebox]"; needs a running pyro-server (FIREBOX_PYRO_URL, FIREBOX_PYRO_API_KEY).
"""

from __future__ import annotations

from typing import Any

from .providers import Completion, ProviderError

INSTALL_HINT = ("runtime 'firebox' needs SkilLab-Firebox: pip install \"skillab-router[firebox]\" "
                "(Linux with /dev/kvm and a running pyro-server; see https://github.com/spiderth0n/SkilLab-Firebox)")


class FireboxRouterRuntime:
    """Adapts skillab_firebox.FireboxRuntime to the Router's runtime interface; Firebox errors become ProviderError."""

    name = "firebox"
    accepts_profile = True

    def __init__(self, inner: Any, error_types: tuple[type[BaseException], ...], blocked_type: type[BaseException]):
        self.inner, self._errors, self._blocked = inner, error_types, blocked_type

    def complete(self, provider: Any, messages: list[dict], max_tokens: int = 1200, json_mode: bool = False,
                 profile: dict[str, Any] | None = None) -> Completion:
        extra = {"profile": profile} if profile else {}     # an older SkilLab-Firebox still works when there is none
        try:
            return self.inner.complete(provider, messages, max_tokens=max_tokens, json_mode=json_mode, **extra)
        except self._blocked as exc:
            raise ProviderError(f"firebox: skill blocked, not run: {exc}") from exc
        except self._errors as exc:
            raise ProviderError(f"firebox: {exc}") from exc


def make_firebox_runtime(**kwargs: Any) -> FireboxRouterRuntime:
    try:
        from skillab_firebox.errors import FireboxBlocked, FireboxError
        from skillab_firebox.router_backend import FireboxRuntime
    except ImportError as exc:
        raise ProviderError(INSTALL_HINT) from exc
    return FireboxRouterRuntime(FireboxRuntime(**kwargs), (FireboxError,), FireboxBlocked)
