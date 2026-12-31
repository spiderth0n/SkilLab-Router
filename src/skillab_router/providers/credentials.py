r"""Where provider settings and keys come from. Nothing here is ever written to the repository.

Lookup order for each setting (first hit wins):
  1. explicit arguments (for example from code)
  2. environment variables (OPENAI_API_KEY, ...)
  3. a .env file in the current directory, or the file named by SKILLAB_ROUTER_ENV_FILE (gitignored)
  4. the OS keyring, if the optional "keyring" package is installed (pip install "skillab-router[keyring]")
  5. the user config file: SKILLAB_ROUTER_CONFIG, or
       Linux/BSD  $XDG_CONFIG_HOME/skillab-router/config.toml (default ~/.config/skillab-router/config.toml)
       macOS      ~/Library/Application Support/skillab-router/config.toml
       Windows    %APPDATA%\skillab-router\config.toml
"""

from __future__ import annotations

import os
import sys
import tomllib
from pathlib import Path
from typing import Any

from .secrets import mask

KEYRING_SERVICE = "skillab-router"
_SESSION_VALUES: dict[tuple[str, str], str] = {}
_SESSION_DEFAULT: str | None = None


def config_path() -> Path:
    env = os.environ.get("SKILLAB_ROUTER_CONFIG")
    if env:
        return Path(env).expanduser()
    if sys.platform == "win32":
        base = Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming")
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    return base / "skillab-router" / "config.toml"


def read_dotenv(path: str | Path | None = None) -> dict[str, str]:
    p = Path(path or os.environ.get("SKILLAB_ROUTER_ENV_FILE") or ".env")
    if not p.is_file():
        return {}
    out: dict[str, str] = {}
    for line in p.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k = k.strip().removeprefix("export ").strip()
        v = v.strip()
        if len(v) >= 2 and v[0] == v[-1] and v[0] in "'\"":
            v = v[1:-1]
        out[k] = v
    return out


def _keyring():
    try:
        import keyring  # type: ignore[import-not-found]
    except Exception:  # noqa: BLE001 - optional
        return None
    return keyring


class CredentialStore:
    @classmethod
    def clear_session(cls) -> None:
        global _SESSION_DEFAULT
        _SESSION_VALUES.clear()
        _SESSION_DEFAULT = None

    def __init__(self, path: str | Path | None = None, env: dict[str, str] | None = None, dotenv: str | Path | None = None,
                 use_keyring: bool = True):
        self.path = Path(path) if path else config_path()
        self.env = dict(os.environ if env is None else env)
        self.dotenv = read_dotenv(dotenv)
        self.keyring = _keyring() if use_keyring else None

    # ------------------------------------------------------------------ file

    def load_file(self) -> dict[str, Any]:
        if not self.path.is_file():
            return {}
        with self.path.open("rb") as fh:
            return tomllib.load(fh)

    def _write_file(self, data: dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        lines = ["# SkilLab-Router local settings. Keep this file private; never commit it.", ""]
        if data.get("default"):
            lines.append("[default]")
            lines += [f"{k} = {_q(v)}" for k, v in data["default"].items()]
            lines.append("")
        for name, table in sorted((data.get("providers") or {}).items()):
            lines.append(f"[providers.{name}]")
            lines += [f"{k} = {_q(v)}" for k, v in table.items()]
            lines.append("")
        self.path.write_text("\n".join(lines), encoding="utf-8")
        try:
            os.chmod(self.path, 0o600)
        except OSError:
            pass

    # ------------------------------------------------------------------ lookup

    def lookup(self, provider: str, setting: Any) -> tuple[str | None, str]:
        """(value, source) for one Setting of one provider."""
        for var in setting.env:
            if self.env.get(var):
                return self.env[var], f"env:{var}"
        if (provider, setting.name) in _SESSION_VALUES:
            return _SESSION_VALUES[(provider, setting.name)], "session"
        for var in setting.env:
            if self.dotenv.get(var):
                return self.dotenv[var], f".env:{var}"
        if setting.secret and self.keyring is not None:
            try:
                v = self.keyring.get_password(KEYRING_SERVICE, f"{provider}.{setting.name}")
            except Exception:  # noqa: BLE001 - a broken keyring backend must not break routing
                v = None
            if v:
                return v, "keyring"
        v = ((self.load_file().get("providers") or {}).get(provider) or {}).get(setting.name)
        if v not in (None, ""):
            return str(v), f"config:{self.path}"
        return setting.default, "default" if setting.default else "missing"

    def resolve(self, provider_cls: Any) -> dict[str, Any]:
        out = {}
        for s in provider_cls.settings:
            v, _ = self.lookup(provider_cls.name, s)
            if v is not None:
                out[s.name] = v
        table = (self.load_file().get("providers") or {}).get(provider_cls.name) or {}
        if table.get("model"):
            out["model"] = table["model"]
        return out

    def default_provider(self) -> str | None:
        return self.env.get("SKILLAB_ROUTER_PROVIDER") or _SESSION_DEFAULT or self.dotenv.get("SKILLAB_ROUTER_PROVIDER") or \
            (self.load_file().get("default") or {}).get("provider")

    def describe(self, provider_cls: Any) -> list[dict[str, Any]]:
        rows = []
        for s in provider_cls.settings:
            v, src = self.lookup(provider_cls.name, s)
            rows.append({"setting": s.name, "value": mask(v) if s.secret else (v or "(not set)"), "source": src,
                         "secret": s.secret, "required": s.required, "env": list(s.env)})
        return rows

    # ------------------------------------------------------------------ changes

    def set(self, provider: str, setting: str, value: str, secret: bool = False, prefer_keyring: bool = False,
            persist: bool = False) -> str:
        if secret and prefer_keyring:
            if self.keyring is None:
                raise RuntimeError("keyring is not installed (pip install \"skillab-router[keyring]\")")
            self.keyring.set_password(KEYRING_SERVICE, f"{provider}.{setting}", value)
            return "keyring"
        if not persist:
            _SESSION_VALUES[(provider, setting)] = value
            return "session"
        data = self.load_file()
        data.setdefault("providers", {}).setdefault(provider, {})[setting] = value
        self._write_file(data)
        return str(self.path)

    def set_default(self, provider_spec: str, persist: bool = False) -> str:
        global _SESSION_DEFAULT
        if not persist:
            _SESSION_DEFAULT = provider_spec
            return "session"
        data = self.load_file()
        data.setdefault("default", {})["provider"] = provider_spec
        self._write_file(data)
        return str(self.path)

    def remove(self, provider: str, setting: str | None = None) -> list[str]:
        removed = []
        if setting:
            if _SESSION_VALUES.pop((provider, setting), None) is not None:
                removed.append(f"session:{setting}")
        else:
            for k in [key for key in list(_SESSION_VALUES) if key[0] == provider]:
                _SESSION_VALUES.pop(k, None)
                removed.append(f"session:{k[1]}")
        data = self.load_file()
        table = (data.get("providers") or {}).get(provider)
        if table:
            if setting:
                if table.pop(setting, None) is not None:
                    removed.append(f"config:{setting}")
            else:
                removed += [f"config:{k}" for k in table]
                table.clear()
            if not table:
                data["providers"].pop(provider, None)
            self._write_file(data)
        if self.keyring is not None:
            names = [setting] if setting else ["api_key", "api_token"]
            for n in names:
                try:
                    self.keyring.delete_password(KEYRING_SERVICE, f"{provider}.{n}")
                    removed.append(f"keyring:{n}")
                except Exception:  # noqa: BLE001
                    pass
        return removed


def _q(v: Any) -> str:
    s = str(v).replace("\\", "\\\\").replace('"', '\\"')
    return f'"{s}"'
