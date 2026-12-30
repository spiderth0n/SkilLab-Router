#!/usr/bin/env python3
"""Cost Sentinel: spend per skill and per request, with an alert when a request costs far more than usual for its skill.

Every amount comes from a measured cost, or from measured tokens times a price someone set. There is no built-in price
list: a model without a price is unpriced, and then only its tokens are compared. "Usual" is the median of the earlier
requests of the same skill, and it needs a few of them first. Standard library only, offline, deterministic.

    python cost_sentinel.py records.json --prices prices.json          # or - for stdin

records.json: [{"skill", "request", "model", "tokens_in", "tokens_out"}, ...] oldest first; a measured "cost" is used as it is.
prices.json: {"<model>": {"in": 0.5, "out": 1.5}}, per million tokens, in whatever currency you use everywhere.
"""
from __future__ import annotations

import argparse
import json
import math
import statistics
import sys
from pathlib import Path
from typing import Any

FACTOR, MIN_HISTORY = 3.0, 5
NEXT = {"alert": ["Look at the request that stands out", "Show the spend per skill", "Change the alert level"],
        "normal": ["Show the spend per skill", "Show the latest requests", "Change the alert level"],
        "unpriced": ["Set a price for the model", "Show the tokens per request", "Check another skill"],
        "not_enough_data": ["Check again after more requests", "Show the spend per skill", "Set a price for a model"]}


def _num(v: Any, what: str) -> float | None:
    if v is None:
        return None
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or v < 0:
        raise ValueError(f"{what} must be a number of at least 0, not {v!r}")
    return v


def _price(prices: dict[str, Any], model: str | None) -> tuple[float, float] | None:
    p = prices.get(model or "")
    if p is None:
        return None
    if not isinstance(p, dict) or p.get("in") is None or p.get("out") is None:
        raise ValueError(f"the price of {model} needs an \"in\" and an \"out\" amount")
    return _num(p["in"], "a price"), _num(p["out"], "a price")


def cost_of(rec: dict[str, Any], prices: dict[str, Any]) -> tuple[float | None, float | None]:
    """(cost, tokens) of one request. Either is None when it was not measured or has no price."""
    tin, tout = _num(rec.get("tokens_in"), "tokens_in"), _num(rec.get("tokens_out"), "tokens_out")
    tokens = None if tin is None or tout is None else tin + tout
    if rec.get("cost") is not None:
        return _num(rec["cost"], "cost"), tokens
    p = _price(prices, rec.get("model"))
    return (None if p is None or tokens is None else (tin * p[0] + tout * p[1]) / 1e6), tokens


def review(records: list[dict[str, Any]], prices: dict[str, Any] | None = None, factor: float = FACTOR,
           min_history: int = MIN_HISTORY, latest_only: bool = False) -> dict[str, Any]:
    """Totals per skill, and an alert for each request above factor x the median of the earlier ones. records: oldest first."""
    if not isinstance(records, list) or not all(isinstance(r, dict) for r in records):
        raise ValueError("records must be a list of requests")
    if not _num(factor, "factor") or factor <= 1 or min_history < 1:
        raise ValueError("factor must be above 1 and min_history at least 1")
    skills: dict[str, dict[str, Any]] = {}
    past: dict[tuple[str, str], list[float]] = {}
    alerts, judged = [], 0
    for i, r in enumerate(records):
        sid = r.get("skill") or "no skill"
        cost, tokens = cost_of(r, prices or {})
        s = skills.setdefault(sid, {"skill": sid, "requests": 0, "spend": None, "priced": 0, "unpriced": 0, "tokens": None, "unmeasured": 0})
        s["requests"] += 1
        s["unmeasured"] += tokens is None and cost is None
        s["unpriced"] += cost is None
        if tokens is not None:
            s["tokens"] = (s["tokens"] or 0) + tokens
        if cost is not None:
            s["priced"] += 1
            s["spend"] = (s["spend"] or 0) + cost
        kind, val = ("cost", cost) if cost is not None else ("tokens", tokens)
        if val is None:
            continue
        before = past.setdefault((sid, kind), [])
        if len(before) >= min_history and (not latest_only or i == len(records) - 1):
            judged += 1
            usual = statistics.median(before)
            if usual > 0 and val > factor * usual:
                alerts.append({"skill": sid, "request": r.get("request"), "measure": kind, "value": val, "usual": usual,
                               "times": round(val / usual, 2), "earlier_requests": len(before)})
        before.append(val)
    for s in skills.values():
        mine = past.get((s["skill"], "cost"))
        s["usual_cost"] = statistics.median(mine) if mine else None
    priced, missing = sum(s["priced"] for s in skills.values()), sorted({str(r.get("model")) for r in records if cost_of(r, prices or {})[0] is None and cost_of(r, prices or {})[1] is not None})
    verdict = "alert" if alerts else "unpriced" if records and not priced else "normal" if judged else "not_enough_data"
    if alerts:
        a = alerts[-1]
        said = f"{len(alerts)} request{'s' if len(alerts) > 1 else ''} above {factor:g} times the usual. Latest: {a['request'] or 'unnamed'} on {a['skill']}, {a['value']:g} {a['measure'] if a['measure'] == 'tokens' else 'spent'} against a usual {a['usual']:g}."
    elif verdict == "unpriced":
        said = f"No cost is known for these {len(records)} requests." if len(records) != 1 else "No cost is known for this request."
    elif verdict == "normal":
        said = f"{judged} request{'s' if judged != 1 else ''} compared with earlier ones, none above {factor:g} times the usual."
    else:
        said = f"No skill has {min_history} earlier requests to compare with yet."
    if missing:
        said += f" No price is set for: {', '.join(missing)}."
    return {"verdict": verdict, "summary": said, "alerts": alerts, "skills": sorted(skills.values(), key=lambda s: (-(s["spend"] or 0), s["skill"])),
            "total_spend": sum(s["spend"] or 0 for s in skills.values()) if priced else None, "unpriced_models": missing, "next_options": NEXT[verdict]}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("records", help="JSON list of requests, or - for stdin")
    ap.add_argument("--prices", help="JSON file with a price per million tokens for each model")
    ap.add_argument("--factor", type=float, default=FACTOR, help="alert above this many times the usual (default 3)")
    ap.add_argument("--min-history", type=int, default=MIN_HISTORY, help="earlier requests a skill needs first (default 5)")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    try:
        recs = json.loads(sys.stdin.read() if a.records == "-" else Path(a.records).read_text(encoding="utf-8"))
        rep = review(recs, json.loads(Path(a.prices).read_text(encoding="utf-8")) if a.prices else None, a.factor, a.min_history)
    except (OSError, ValueError) as exc:
        ap.error(str(exc))
    if a.json:
        print(json.dumps(rep, indent=2, ensure_ascii=False))
    else:
        print(f"Summary: {rep['summary']}")
        for s in rep["skills"]:
            print(f"- {s['skill']}: {s['requests']} requests, spend {'unknown' if s['spend'] is None else format(s['spend'], 'g')}, tokens {'unknown' if s['tokens'] is None else s['tokens']}")
        print(f"Verdict: {rep['verdict'].replace('_', ' ').upper()}\nNext options:")
        print("\n".join(f"{i}. {o}" for i, o in enumerate(rep["next_options"], 1)))
    return 1 if rep["verdict"] == "alert" else 0


if __name__ == "__main__":
    raise SystemExit(main())
