#!/usr/bin/env python3
"""Rate-limit Guardian: compare a session's measured tokens with its quota, and slow down or stop before it runs out.

It only counts what was measured. A call without a token count is reported as unmeasured, never estimated, and without a
quota there is no verdict. It works out the pause but does not wait: whoever calls it does that (in SkilLab-Router, P-Delay).
Standard library only, offline, deterministic.

    python rate_limit_guardian.py 1200 900 2400 --quota 5000
    python rate_limit_guardian.py --file calls.json --quota 5000 --json     # or - for stdin

calls.json: [1200, 900, null] or [{"tokens": 1200}, ...]. null means the provider reported no count.
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path
from typing import Any

WARN, MAX_DELAY_MS = 0.8, 5000
NEXT = {"allow": ["Keep going", "Show the measured use per call", "Change the warn level"],
        "throttle": ["Raise the session quota", "Show the measured use per call", "Start a new session"],
        "stop": ["Raise the session quota", "Start a new session", "Show the measured use per call"],
        "not_judged": ["Set a session quota", "Show the measured use per call", "Go on without a limit"]}


def number(value: Any, what: str, least: float = 0) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < least:
        raise ValueError(f"{what} must be a number of at least {least:g}, not {value!r}")
    return value


def evaluate(calls: list[Any], quota: float | None = None, warn: float = WARN, max_delay_ms: float = MAX_DELAY_MS) -> dict[str, Any]:
    """Verdict for the next call: allow, throttle (with delay_ms), stop, or not_judged when there is no quota."""
    if not isinstance(calls, list):
        raise ValueError("calls must be a list of token counts")
    counts = [c.get("tokens") if isinstance(c, dict) else c for c in calls]
    measured = [number(c, "a token count") for c in counts if c is not None]
    if not 0 < number(warn, "warn") <= 1:
        raise ValueError("warn must be above 0 and at most 1")
    number(max_delay_ms, "max_delay_ms")
    used, biggest, missing = sum(measured), max(measured, default=0), len(counts) - len(measured)
    rep: dict[str, Any] = {"verdict": "not_judged", "used": used, "quota": quota, "left": None, "share": None, "delay_ms": 0,
                           "largest_call": biggest, "calls": len(counts), "unmeasured_calls": missing}
    if quota is None:
        rep["summary"] = f"{used:,} tokens measured. No session quota is set, so there is nothing to compare them with."
    else:
        if number(quota, "quota") <= 0:
            raise ValueError("quota must be above 0")
        rep["left"], rep["share"] = max(0, quota - used), round(used / quota, 4)
        said = f"{used:,} of {quota:,} tokens used ({math.floor(100 * used / quota)} percent)"
        if used >= quota:
            rep.update(verdict="stop", summary=f"{said}. The quota is used up.")
        elif used + biggest > quota:
            rep.update(verdict="stop", summary=f"{said}. {quota - used:,} are left and the largest call so far took {biggest:,}, so the next one may not fit.")
        elif used >= warn * quota:
            # the pause grows from a tenth of the maximum at the warn level to the maximum at the quota
            depth = (used / quota - warn) / (1 - warn) if warn < 1 else 1
            rep.update(verdict="throttle", delay_ms=round(max_delay_ms * (0.1 + 0.9 * depth)))
            rep["summary"] = f"{said}. Slowing down: {rep['delay_ms']:,} ms before the next call."
        else:
            rep.update(verdict="allow", summary=f"{said}. The next call can run.")
    if missing:
        rep["summary"] += f" {missing} call{'s' if missing > 1 else ''} reported no token count, so the real use is higher."
    return {**rep, "next_options": NEXT[rep["verdict"]]}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("tokens", nargs="*", type=int, help="measured tokens per call")
    ap.add_argument("--file", help="JSON list of calls, or - for stdin")
    ap.add_argument("--quota", type=float, help="session quota in tokens")
    ap.add_argument("--warn", type=float, default=WARN, help="share of the quota where slowing down starts (default 0.8)")
    ap.add_argument("--max-delay-ms", type=float, default=MAX_DELAY_MS)
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    try:
        calls = json.loads(sys.stdin.read() if a.file == "-" else Path(a.file).read_text(encoding="utf-8")) if a.file else a.tokens
        quota = int(a.quota) if a.quota is not None and a.quota.is_integer() else a.quota
        rep = evaluate(calls, quota, a.warn, a.max_delay_ms)
    except (OSError, ValueError) as exc:
        ap.error(str(exc))
    if a.json:
        print(json.dumps(rep, indent=2))
    else:
        print(f"Summary: {rep['summary']}\nVerdict: {rep['verdict'].replace('_', ' ').upper()}\nNext options:")
        print("\n".join(f"{i}. {o}" for i, o in enumerate(rep["next_options"], 1)))
    return 1 if rep["verdict"] == "stop" else 0


if __name__ == "__main__":
    raise SystemExit(main())
