"""Shared-key auth for the Router's HTTP API and its MCP-over-HTTP endpoint.

One key protects both. It comes from the user, never from us: nothing here generates, stores or writes a key.
Lookup order:
  1. SKILLAB_ROUTER_KEY (environment)
  2. SKILLAB_ROUTER_TOKEN (environment; the older name, still honoured)
  3. [server] key = "..." in the Router config file (see providers.credentials.config_path)
When no key is set, auth is off and the server logs a warning at startup.
"""

from __future__ import annotations

import hmac
import logging
import os
import tomllib
from pathlib import Path

log = logging.getLogger("skillab_router.auth")

ENV_KEY = "SKILLAB_ROUTER_KEY"
ENV_TOKEN_OLD = "SKILLAB_ROUTER_TOKEN"


def _config_key(path: str | Path | None = None) -> str | None:
    from .providers.credentials import config_path

    p = Path(path) if path else config_path()
    try:
        with p.open("rb") as fh:
            data = tomllib.load(fh)
    except (OSError, tomllib.TOMLDecodeError):
        return None
    server = data.get("server")
    v = server.get("key") if isinstance(server, dict) else None
    return str(v) if v not in (None, "") else None


def resolve_key(explicit: str | None = None, env: dict[str, str] | None = None,
                config: str | Path | None = None) -> tuple[str | None, str]:
    """(key, source). source is "argument", "env:...", "config", or "none"."""
    if explicit:
        return explicit, "argument"
    env = os.environ if env is None else env
    for var in (ENV_KEY, ENV_TOKEN_OLD):
        if env.get(var):
            return env[var], f"env:{var}"
    v = _config_key(config)
    if v:
        return v, "config"
    return None, "none"


def check_bearer(header: str, key: str) -> bool:
    """Constant-time check of an 'Authorization: Bearer <key>' header."""
    return hmac.compare_digest(header.encode("utf-8"), f"Bearer {key}".encode())


def warn_if_open(key: str | None, where: str) -> None:
    if not key:
        log.warning("%s: no router key set (SKILLAB_ROUTER_KEY or [server] key in the config file); auth is OFF. "
                    "Set a key before exposing this server beyond localhost.", where)
