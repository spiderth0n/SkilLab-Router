"""Balance: check the tier mix of a proposed skill combination against a proficiency vector (standard library only, every OS).

The four tiers are handy, coding, architecture and sentinel. Balance works out a target share for each tier from the
style-twin proficiency vector, compares it with the combination and gives one verdict:

    balanced    no tier is far from its target
    flag        a tier is well over or under its target, so a corrective mix is suggested
    refuse      the mix leans too far one way; the package step will not build it
    not_judged  fewer skills than min_skills, so there is no mix to judge

Balance only reads the vector. It does not score anyone, so its advice is only as good as the vector it is given.
Without a vector it uses the tier weights from the config alone.

    python balance.py check --mix coding=4,handy=1
    python balance.py check commit-craft namekit tidy-comments --profile profile.json --json
    python balance.py config
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any

TIERS = ("handy", "coding", "architecture", "sentinel")
ON, OFF = ("1", "on", "true", "yes"), ("0", "off", "false", "no")
DEFAULTS: dict[str, Any] = {
    "enabled": False,       # the check before a skill runs; the package step always checks
    "flag_skew": 0.25,      # flag a tier more than this far from its target share
    "refuse_skew": 0.40,    # refuse a tier more than this far over its target share ...
    "min_excess": 2,        # ... when it is also at least this many skills over
    "max_share": 0.80,      # refuse any tier above this share, whatever the vector says
    "min_skills": 2,        # fewer skills than this is not a mix
    "window": 5,            # how many recent session skills count with the next one
    "floor": 0.5,           # added to every tier score, so a score of 0 does not remove a tier
    "tier_weights": {"handy": 1.0, "coding": 1.0, "architecture": 1.0, "sentinel": 0.5},
    "dimensions": {"handy": ["prompting", "writing"], "coding": ["coding"], "architecture": ["architecture"],
                   "sentinel": ["review", "testing"]},
}
SHARES = ("flag_skew", "refuse_skew", "max_share")
COUNTS = {"min_excess": 1, "min_skills": 2, "window": 1}
SETTINGS = (*SHARES, *COUNTS, "floor")


def config_path() -> Path:
    env = os.environ.get("SKILLAB_BALANCE_CONFIG")
    return Path(env).expanduser() if env else Path.home() / ".skillab" / "balance.json"


def _number(key: str, v: Any) -> float:
    try:
        f = float("nan") if isinstance(v, bool) else float(v)
    except (TypeError, ValueError):
        f = float("nan")
    if key in SHARES and 0 <= f <= 1:
        return f
    if key in COUNTS and f >= COUNTS[key] and f == int(f):
        return int(f)
    if key not in SHARES and key not in COUNTS and 0 <= f < float("inf"):
        return f
    want = ("a number from 0 to 1" if key in SHARES else f"a whole number of at least {COUNTS[key]}" if key in COUNTS
            else "a number of at least 0")
    raise ValueError(f"balance setting {key} must be {want}, got {v!r}")


def with_overrides(cfg: dict[str, Any], values: dict[str, Any] | None) -> dict[str, Any]:
    """A copy of cfg with the given settings applied. Unknown settings and bad values raise ValueError."""
    out = {**cfg, "tier_weights": dict(cfg["tier_weights"]), "dimensions": dict(cfg["dimensions"])}
    for k, v in (values or {}).items():
        if k in SETTINGS:
            out[k] = _number(k, v)
        elif k == "enabled" and isinstance(v, bool):
            out[k] = v
        elif k == "tier_weights" and isinstance(v, dict) and set(v) <= set(TIERS):
            out[k].update({t: _number(f"tier_weights.{t}", w) for t, w in v.items()})
        elif k == "dimensions" and isinstance(v, dict) and set(v) <= set(TIERS) and all(isinstance(x, list) for x in v.values()):
            out[k].update(v)
        else:
            raise ValueError(f"unknown or invalid balance setting {k!r}")
    if not sum(out["tier_weights"].values()):
        raise ValueError("balance setting tier_weights must leave at least one tier above 0")
    return out


def load_config(overrides: dict[str, Any] | None = None) -> dict[str, Any]:
    """Defaults, then the config file, then SKILLAB_BALANCE_* env vars, then overrides. A bad value raises ValueError."""
    try:
        text = config_path().read_text(encoding="utf-8")
    except FileNotFoundError:
        text = "{}"
    except OSError as exc:
        raise ValueError(f"cannot read {config_path()}: {exc}") from exc
    try:
        data = json.loads(text)
    except ValueError as exc:
        raise ValueError(f"{config_path()} is not valid JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError(f"{config_path()} must hold a JSON object")
    cfg = with_overrides(DEFAULTS, data)
    env = os.environ
    cfg = with_overrides(cfg, {k: env["SKILLAB_BALANCE_" + k.upper()] for k in SETTINGS if env.get("SKILLAB_BALANCE_" + k.upper())})
    switch = env.get("SKILLAB_BALANCE", "").strip().lower()
    if switch in ON or switch in OFF:
        cfg["enabled"] = switch in ON
    return with_overrides(cfg, overrides)


def find_vector(profile: Any) -> dict[str, Any] | None:
    """The proficiency vector inside a modulator output, or the vector itself. None when there is none."""
    if not isinstance(profile, dict):
        return None
    vec = profile.get("proficiency_vector", profile)
    return vec if isinstance(vec, dict) and isinstance(vec.get("scores"), dict) and vec["scores"] else None


def _unit(v: Any, default: float) -> float:
    return min(1.0, max(0.0, float(v))) if isinstance(v, (int, float)) and not isinstance(v, bool) and v == v else default


def target_shares(vector: dict[str, Any] | None, cfg: dict[str, Any]) -> dict[str, float]:
    """Target share per tier. A score with low confidence counts as closer to a neutral 0.5."""
    scores = (vector or {}).get("scores") or {}
    conf = (vector or {}).get("confidence")
    conf = conf if isinstance(conf, dict) else {}
    raw = {}
    for t in TIERS:
        vals = []
        for d in cfg["dimensions"].get(t) or []:
            c = _unit(conf.get(d), 1.0) if d in scores else 0.0
            vals.append(c * _unit(scores.get(d), 0.5) + (1 - c) * 0.5)
        raw[t] = cfg["tier_weights"][t] * (cfg["floor"] + (sum(vals) / len(vals) if vals else 0.5))
    total = sum(raw.values())
    if not total:
        raw, total = dict(cfg["tier_weights"]), sum(cfg["tier_weights"].values())
    return {t: raw[t] / total for t in TIERS}


def ideal_counts(shares: dict[str, float], n: int, current: dict[str, int]) -> dict[str, int]:
    """Whole numbers of skills closest to the target shares (largest remainder; ties keep what is already there)."""
    out = {t: int(shares[t] * n + 1e-9) for t in TIERS}
    rest = sorted(TIERS, key=lambda t: (-round(shares[t] * n - out[t], 6), -(current[t] - out[t]), TIERS.index(t)))
    for t in rest[:n - sum(out.values())]:
        out[t] += 1
    return out


def _list(parts: list[str]) -> str:
    return parts[0] if len(parts) == 1 else ", ".join(parts[:-1]) + " and " + parts[-1] if parts else ""


def evaluate(counts: dict[str, int], profile: Any = None, config: dict[str, Any] | None = None) -> dict[str, Any]:
    """Judge a mix given as skills per tier, for example {"coding": 4, "handy": 1}."""
    cfg = config or load_config()
    if set(counts) - set(TIERS):
        raise ValueError(f"unknown tier {sorted(set(counts) - set(TIERS))[0]!r}; use {', '.join(TIERS)}")
    if any(isinstance(v, bool) or not isinstance(v, int) or v < 0 for v in counts.values()):
        raise ValueError("skills per tier must be whole numbers of at least 0")
    counts = {t: counts.get(t, 0) for t in TIERS}
    n, vector = sum(counts.values()), find_vector(profile)
    target = target_shares(vector, cfg)
    rep: dict[str, Any] = {"verdict": "not_judged", "total": n, "counts": counts,
                           "shares": {t: round(counts[t] / n, 3) if n else 0.0 for t in TIERS},
                           "target_shares": {t: round(v, 3) for t, v in target.items()},
                           "vector_used": vector is not None, "over": [], "under": [], "reasons": [],
                           "corrective_mix": {"target": dict(counts), "remove": {}, "add": {}},
                           "thresholds": {k: cfg[k] for k in (*SHARES, "min_excess", "min_skills")}}
    if n < cfg["min_skills"]:
        rep["summary"] = f"{n} skill{'' if n == 1 else 's'} is not a mix, so Balance did not judge it (minimum {cfg['min_skills']})."
        return rep
    ideal = ideal_counts(target, n, counts)
    refuse = False
    for t in sorted(TIERS, key=lambda t: target[t] - counts[t] / n):  # the most overweight tier first
        skew, excess = round(counts[t] / n - target[t], 6), counts[t] - ideal[t]
        said = f"{counts[t]} of {n} skills are {t} ({counts[t] / n:.0%}, target {target[t]:.0%})"
        if counts[t] / n > cfg["max_share"]:
            refuse = True
            rep["reasons"].append(f"{said}: above the {cfg['max_share']:.0%} limit for one tier")
        elif skew > cfg["refuse_skew"] and excess >= cfg["min_excess"]:
            refuse = True
            rep["reasons"].append(f"{said}: more than {cfg['refuse_skew'] * 100:.0f} points over target")
        elif abs(skew) > cfg["flag_skew"] and excess:
            rep["reasons"].append(f"{said}: {'over' if skew > 0 else 'under'} target")
        else:
            continue
        rep["over" if skew > 0 else "under"].append(t)
    if not rep["reasons"]:
        rep.update(verdict="balanced", summary=f"The mix of {n} skills is balanced.")
        return rep
    remove = {t: counts[t] - ideal[t] for t in TIERS if counts[t] > ideal[t]}
    add = {t: ideal[t] - counts[t] for t in TIERS if ideal[t] > counts[t]}
    rep.update(verdict="refuse" if refuse else "flag", corrective_mix={"target": ideal, "remove": remove, "add": add})
    fix = (f" Swap {_list([f'{v} {t}' for t, v in remove.items()])} for {_list([f'{v} {t}' for t, v in add.items()])}." if add else "")
    rep["summary"] = f"{'Too far off balance' if refuse else 'Off balance'}: {'; '.join(rep['reasons'])}.{fix}"
    return rep


def parse_mix(text: str) -> dict[str, int]:
    """Read "coding=4,handy=1"."""
    out: dict[str, int] = {}
    for part in filter(None, (p.strip() for p in text.split(","))):
        tier, _, n = part.partition("=")
        if not n.strip().isdigit():
            raise ValueError(f"write a mix as tier=number, for example coding=4,handy=1 (got {part!r})")
        out[tier.strip().lower()] = out.get(tier.strip().lower(), 0) + int(n)
    return out


def parse_settings(pairs: list[str] | None) -> dict[str, Any]:
    """Read ["max_share=0.9", ...] as overrides."""
    bad = next((p for p in pairs or [] if "=" not in p), None)
    if bad is not None:
        raise ValueError(f"write a setting as name=value, for example max_share=0.9 (got {bad!r})")
    return {k.strip(): v.strip() for k, v in (p.split("=", 1) for p in pairs or [])}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Balance: check the tier mix of a skill combination")
    ap.add_argument("action", choices=["check", "config"])
    ap.add_argument("skills", nargs="*", help="Skill ids, looked up in skills.manifest.json")
    ap.add_argument("--mix", help="Skills per tier instead of ids, for example coding=4,handy=1")
    ap.add_argument("--manifest", help="skills.manifest.json; default: the one in this checkout")
    ap.add_argument("--profile", help="Style-twin modulator output or proficiency vector (JSON file)")
    ap.add_argument("--set", action="append", metavar="NAME=VALUE", help="Override a setting for this run (repeatable)")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    try:
        cfg = load_config(parse_settings(a.set))
        if a.action == "config":
            print(json.dumps({**cfg, "config_path": str(config_path())}, indent=2))
            return 0
        counts = parse_mix(a.mix or "")
        if a.skills:
            path = Path(a.manifest).expanduser() if a.manifest else next(
                (r / "skills.manifest.json" for r in Path(__file__).resolve().parents if (r / "skills.manifest.json").is_file()), None)
            if path is None:
                raise ValueError("no skills.manifest.json found; pass --manifest or --mix")
            tiers = {s["id"]: s["tier"] for s in json.loads(path.read_text(encoding="utf-8"))["skills"]}
            for sid in dict.fromkeys(a.skills):
                if sid not in tiers:
                    raise ValueError(f"no skill with id {sid!r} in {path}")
                counts[tiers[sid]] = counts.get(tiers[sid], 0) + 1
        profile = json.loads(Path(a.profile).expanduser().read_text(encoding="utf-8")) if a.profile else None
        rep = evaluate(counts, profile, cfg)
    except (OSError, ValueError) as exc:
        ap.error(str(exc))
    print(json.dumps(rep, indent=2) if a.json else f"Verdict: {rep['verdict']}\n{rep['summary']}")
    return 1 if rep["verdict"] == "refuse" else 0


if __name__ == "__main__":
    sys.exit(main())
