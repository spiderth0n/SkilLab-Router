"""Style-twin delay preference for P-Delay (style-twin skeleton, SkilLab-Router-V1).

Reads a delay preference from a loaded style-twin profile. It uses an explicit delay field when the profile has
one (proficiency_vector.delay_ms, style_profile.delay_ms or a "delay" object). Otherwise, if the captured corpus
left timing metadata (how long the user pauses before complex answers), it derives one: the median pause before
complex answers, capped. Nothing here touches proficiency scoring; it only reads.
"""
from __future__ import annotations

import statistics
from typing import Any

MAX_DERIVED_MS = 5000
TIMING_KEYS = ("pause_before_complex_ms", "pauses_before_complex_ms", "complex_answer_pause_ms", "response_latency_ms")


def _num(v: Any) -> float | None:
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    return float(v) if v >= 0 else None


def _timing_values(profile: dict[str, Any]) -> list[float]:
    vals: list[float] = []
    holders = [profile, profile.get("style_profile"), profile.get("proficiency_vector")]
    for h in holders:
        if not isinstance(h, dict):
            continue
        timing = h.get("timing") if isinstance(h.get("timing"), dict) else h
        for key in TIMING_KEYS:
            v = timing.get(key)
            if isinstance(v, list):
                vals += [x for x in (_num(i) for i in v) if x is not None]
            elif _num(v) is not None:
                vals.append(_num(v))
        events = timing.get("events")
        if isinstance(events, list):
            for e in events:
                if isinstance(e, dict) and e.get("complex", True):
                    x = _num(e.get("pause_ms"))
                    if x is not None:
                        vals.append(x)
    return vals


def derive_delay_ms(profile: Any) -> int | None:
    """Median captured pause before complex answers, in ms (capped), or None when there is no timing metadata."""
    if not isinstance(profile, dict):
        return None
    vals = _timing_values(profile)
    if not vals:
        return None
    return int(round(min(statistics.median(vals), MAX_DERIVED_MS)))


def delay_preference(profile: Any) -> dict[str, Any] | None:
    """The delay field to store in the style profile / proficiency vector: {"delay_ms", "source"} or None."""
    from . import pdelay

    if not isinstance(profile, dict):
        return None
    explicit = pdelay.style_delay_ms(profile)
    if explicit is not None:
        return {"delay_ms": explicit, "source": "profile"}
    derived = derive_delay_ms(profile)
    return {"delay_ms": derived, "source": "corpus_timing"} if derived is not None else None


def with_delay_field(profile: dict[str, Any]) -> dict[str, Any]:
    """Return a copy of a modulator output whose proficiency_vector carries the derived delay field."""
    import copy

    out = copy.deepcopy(profile)
    pref = delay_preference(out)
    vec = out.get("proficiency_vector")
    if pref is not None and isinstance(vec, dict):
        vec["delay_ms"] = pref["delay_ms"]
        vec["delay_source"] = pref["source"]
    return out
