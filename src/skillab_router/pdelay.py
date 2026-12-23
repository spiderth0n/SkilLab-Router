"""P-Delay (Professional Delay): resolve the configurable pause before a skill runs (standard library only).

Precedence: global off switch (wins over all) > per request > per skill > style-twin delay preference > tier default.
Every delay comes from config: built-in defaults below are only used when the config file does not set them.
This script only computes the delay; it never sleeps unless asked with --apply.

    python p_delay.py resolve --tier coding
    python p_delay.py resolve --tier handy --skill invoice-drafting --request-ms 250
    python p_delay.py config
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

DEFAULT_TIER_DELAYS_MS: dict[str, int] = {"handy": 400, "coding": 800, "architecture": 1500, "sentinel": 1500}
DEFAULT_MAX_DELAY_MS = 10000
OFF_VALUES = ("0", "off", "false", "no", "disabled")


def config_path() -> Path:
    env = os.environ.get("SKILLAB_PDELAY_CONFIG")
    return Path(env).expanduser() if env else Path.home() / ".skillab" / "p-delay.json"


def switched_off() -> bool:
    """True when SKILLAB_PDELAY explicitly turns P-Delay off."""
    return os.environ.get("SKILLAB_PDELAY", "").strip().lower() in OFF_VALUES


def load_config(path: str | Path | None = None) -> dict[str, Any]:
    """Effective config: defaults, overlaid by the config file, overlaid by environment variables."""
    cfg: dict[str, Any] = {"enabled": False, "tiers": dict(DEFAULT_TIER_DELAYS_MS), "skills": {},
                           "max_delay_ms": DEFAULT_MAX_DELAY_MS, "use_style_twin": True, "package_delay_ms": None}
    p = Path(path).expanduser() if path else config_path()
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    if isinstance(data, dict):
        if isinstance(data.get("enabled"), bool):
            cfg["enabled"] = data["enabled"]
        if isinstance(data.get("tiers"), dict):
            cfg["tiers"].update({str(k).lower(): v for k, v in data["tiers"].items()})
        if isinstance(data.get("skills"), dict):
            cfg["skills"].update({str(k): v for k, v in data["skills"].items()})
        if "max_delay_ms" in data:
            cfg["max_delay_ms"] = data["max_delay_ms"]
        cfg["package_delay_ms"] = data.get("package_delay_ms")
        if isinstance(data.get("use_style_twin"), bool):
            cfg["use_style_twin"] = data["use_style_twin"]
    env = os.environ
    if env.get("SKILLAB_PDELAY", "").strip().lower() in OFF_VALUES:
        cfg["enabled"] = False
    elif env.get("SKILLAB_PDELAY", "").strip().lower() in ("1", "on", "true", "yes"):
        cfg["enabled"] = True
    for tier in list(cfg["tiers"]):
        v = env.get("SKILLAB_PDELAY_" + tier.upper() + "_MS")
        if v not in (None, ""):
            cfg["tiers"][tier] = v
    if env.get("SKILLAB_PDELAY_MAX_MS"):
        cfg["max_delay_ms"] = env["SKILLAB_PDELAY_MAX_MS"]
    if env.get("SKILLAB_PDELAY_PACKAGE_MS"):
        cfg["package_delay_ms"] = env["SKILLAB_PDELAY_PACKAGE_MS"]
    return cfg


def _ms(v: Any) -> int | None:
    if v is None or isinstance(v, bool):
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    if f != f or f < 0:
        return None
    return int(round(f))


def style_delay_ms(profile: Any) -> int | None:
    """Delay preference stored in a style-twin profile or proficiency vector, if any."""
    if not isinstance(profile, dict):
        return None
    for holder in (profile, profile.get("proficiency_vector"), profile.get("style_profile")):
        if not isinstance(holder, dict):
            continue
        for key in ("delay_ms", "p_delay_ms"):
            v = _ms(holder.get(key))
            if v is not None:
                return v
        d = holder.get("delay")
        if isinstance(d, dict):
            v = _ms(d.get("delay_ms", d.get("preferred_ms")))
            if v is not None:
                return v
        elif d is not None:
            v = _ms(d)
            if v is not None:
                return v
    return None


def resolve(tier: str | None = None, skill: str | None = None, request_ms: Any = None, skill_ms: Any = None,
            style_profile: Any = None, config: dict[str, Any] | None = None, enabled: bool | None = None) -> dict[str, Any]:
    """Pick the delay. Returns {"delay_ms", "source", "tier", "skill"}."""
    cfg = config or load_config()
    tier_key = (tier or "handy").lower()
    on = cfg.get("enabled", True) if enabled is None else bool(enabled)
    if not on:
        return {"delay_ms": 0, "source": "off", "tier": tier_key, "skill": skill}
    cap = _ms(cfg.get("max_delay_ms"))
    cap = DEFAULT_MAX_DELAY_MS if cap is None else cap
    choice: tuple[int, str] | None = None
    v = _ms(request_ms)
    if v is not None:
        choice = (v, "request")
    if choice is None:
        v = _ms(skill_ms)
        if v is None and skill:
            v = _ms((cfg.get("skills") or {}).get(skill))
        if v is not None:
            choice = (v, "skill")
    if choice is None and cfg.get("use_style_twin", True):
        v = style_delay_ms(style_profile)
        if v is not None:
            choice = (v, "style_twin")
    if choice is None:
        v = _ms((cfg.get("tiers") or {}).get(tier_key))
        choice = (v if v is not None else DEFAULT_TIER_DELAYS_MS.get(tier_key, 0), "tier_default")
    delay = min(choice[0], cap)
    return {"delay_ms": delay, "source": choice[1], "tier": tier_key, "skill": skill}


def package_delay(request_ms: Any = None, style_profile: Any = None, config: dict[str, Any] | None = None) -> dict[str, Any]:
    """The delay a style-twin package must carry. Returns {"delay_ms", "source"}; raises ValueError when none is set.

    The delay is what turns installable software into something you work with, so a package never falls back to a tier
    default: the value comes from the request, the config, or the delay stored in the style-twin profile.
    """
    cfg = config or load_config()
    twin = style_delay_ms(style_profile) if cfg.get("use_style_twin", True) else None
    for value, source in ((request_ms, "request"), (cfg.get("package_delay_ms"), "config"), (twin, "style_twin")):
        if value is None:
            continue
        cap = _ms(cfg.get("max_delay_ms"))
        ms = min(_ms(value) or 0, DEFAULT_MAX_DELAY_MS if cap is None else cap)
        if ms <= 0:
            raise ValueError(f"a package delay must be more than 0 ms (from {source}: {value!r})")
        return {"delay_ms": ms, "source": source}
    raise ValueError("no delay is configured, and a package needs one: pass delay_ms, or set package_delay_ms in the "
                     "P-Delay config or SKILLAB_PDELAY_PACKAGE_MS")


def apply(delay_ms: int, sleeper: Callable[[float], None] = time.sleep) -> int:
    """Wait delay_ms using the given sleeper (inject a fake one in tests). Returns the delay applied."""
    if delay_ms > 0:
        sleeper(delay_ms / 1000.0)
    return max(0, int(delay_ms))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="P-Delay: resolve the configurable pause before a skill runs.")
    ap.add_argument("action", nargs="?", default="resolve", choices=["resolve", "config"])
    ap.add_argument("--tier", default="handy")
    ap.add_argument("--skill")
    ap.add_argument("--skill-ms", type=float)
    ap.add_argument("--request-ms", type=float)
    ap.add_argument("--profile", help="Style-twin profile JSON")
    ap.add_argument("--config", help="Config file (default SKILLAB_PDELAY_CONFIG or ~/.skillab/p-delay.json)")
    ap.add_argument("--off", action="store_true", help="Resolve as if P-Delay were switched off")
    ap.add_argument("--apply", action="store_true", help="Actually wait for the delay")
    a = ap.parse_args(argv)
    cfg = load_config(a.config)
    if a.action == "config":
        print(json.dumps({**cfg, "config_path": str(Path(a.config).expanduser() if a.config else config_path())}, indent=2))
        return 0
    profile = json.loads(Path(a.profile).expanduser().read_text(encoding="utf-8")) if a.profile else None
    res = resolve(a.tier, a.skill, a.request_ms, a.skill_ms, profile, cfg, enabled=False if a.off else None)
    if a.apply:
        apply(res["delay_ms"])
    print(json.dumps(res))
    return 0


if __name__ == "__main__":
    sys.exit(main())
