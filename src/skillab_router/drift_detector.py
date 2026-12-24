#!/usr/bin/env python3
"""Drift Detector: compare a skill's QG scores, week by week, with its QG baseline.

It reads the files SkilLab-test already writes: evals/golden/baseline.json and the qg.json of each run. A week without a
run stays empty, one week is never enough, and runs on another model are left out, because their scores can't be compared.
The tolerance comes from the baseline file, the same one the QG gate uses for a golden skill. It changes nothing: it names
the drift healer that can propose a fix. Standard library only, offline, deterministic.

    python drift_detector.py --baseline evals/golden/baseline.json runs/*.json
    python drift_detector.py --first-run --tolerance 5 runs/*.json          # skills the baseline file doesn't have
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import statistics
import sys
from pathlib import Path
from typing import Any

MIN_WEEKS = 2
HEALER_TIERS = ("handy", "coding", "architecture")
NEXT = {"drifting": ["Ask the drift healer for a proposal", "Show the weekly scores", "Run QG again"],
        "slipping": ["Run QG again next week", "Show the weekly scores", "Ask the drift healer for a proposal"],
        "steady": ["Check another skill", "Show the weekly scores", "Check again next week"],
        "not_enough_data": ["Run QG again next week", "Show the measured scores", "Check another skill"]}


def _model(m: Any) -> str | None:
    return (m.get("model") or m.get("label")) if isinstance(m, dict) else m


def _rows(runs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """One row per measured score, from QG result files or from plain {skill, date, score} rows."""
    out = []
    for r in runs:
        if not isinstance(r, dict):
            raise ValueError("a run must be a QG result or {skill, date, score}")
        for s in r["skills"] if isinstance(r.get("skills"), list) else [r]:
            score, when = s.get("score"), s.get("date") or r.get("date")
            if not s.get("skill") or isinstance(score, bool) or not isinstance(score, (int, float)) or not 0 <= score <= 100:
                raise ValueError("a run needs a skill and a score from 0 to 100")
            try:
                day = dt.datetime.fromisoformat(str(when).replace("Z", "+00:00"))
            except ValueError as exc:
                raise ValueError(f"a run of {s['skill']} has no usable date: {when!r}") from exc
            day = day.astimezone(dt.UTC) if day.tzinfo else day.replace(tzinfo=dt.UTC)
            out.append({"skill": s["skill"], "tier": s.get("tier"), "score": score, "day": day, "model": _model(s.get("model") or r.get("model"))})
    return sorted(out, key=lambda x: x["day"])


def detect(baseline: dict[str, Any] | None, runs: list[dict[str, Any]], tolerance: float | None = None, skill: str | None = None,
           first_run: bool = False) -> dict[str, Any]:
    """baseline: a QG baseline file or {skill: score}. first_run: skills without a baseline use their first measured run."""
    base = baseline or {}
    scores = base["skills"] if isinstance(base.get("skills"), dict) else {k: v for k, v in base.items() if isinstance(v, (int, float)) and k != "score"}
    file_tol, spread, model = (base.get("threshold") or {}).get("regression_tolerance"), base.get("spread") or {}, _model(base.get("model"))
    rows = [r for r in _rows(runs) if skill in (None, r["skill"])]
    out = []
    for sid in sorted({r["skill"] for r in rows}):
        mine = [r for r in rows if r["skill"] == sid]
        want = model or mine[0]["model"]
        used = [r for r in mine if r["model"] in (None, want) or want is None]
        b, source = scores.get(sid), "baseline file"
        if b is None and first_run and used:
            b, source = used[0]["score"], f"first run on {used[0]['day'].date()}"
        weeks: dict[str, list[float]] = {}
        for r in used:
            y, w, _ = r["day"].isocalendar()
            weeks.setdefault(f"{y}-W{w:02d}", []).append(r["score"])
        week = [{"week": k, "score": round(statistics.fmean(v), 2), "runs": len(v)} for k, v in sorted(weeks.items())]
        tol = tolerance if tolerance is not None else max(file_tol, spread.get(sid, 0)) if file_tol is not None else None
        rep: dict[str, Any] = {"skill": sid, "status": "not_enough_data", "baseline": b, "baseline_source": source if b is not None else None,
                               "tolerance": tol, "weeks": week, "below": None, "healer": None, "left_out_other_model": len(mine) - len(used)}
        if b is None:
            rep["summary"] = f"{sid} has no QG baseline."
        elif tol is None:
            rep["summary"] = f"No tolerance is set for {sid}, in the baseline file or by hand."
        elif len(week) < MIN_WEEKS:
            rep["summary"] = f"{sid} was measured in {len(week)} week{'' if len(week) == 1 else 's'}. Drift needs at least {MIN_WEEKS}."
        else:
            last = week[-1]["score"]
            rep["below"] = round(b - last, 2)
            falling = len(week) >= 3 and week[-3]["score"] > week[-2]["score"] > last and last < b
            rep["status"] = "drifting" if rep["below"] > tol else "slipping" if falling else "steady"
            tier = next((r["tier"] for r in reversed(used) if r["tier"]), None)
            if rep["status"] != "steady" and tier in HEALER_TIERS:
                rep["healer"] = f"drift-healer-{tier}"
            where = f"{abs(rep['below']):g} points {'below' if rep['below'] > 0 else 'above'}" if rep["below"] else "level with"
            rep["summary"] = f"{sid} scored {last:g} in {week[-1]['week']}, {where} its baseline of {b:g} (tolerance {tol:g})."
            if rep["status"] == "slipping":
                rep["summary"] += " Still inside the tolerance, but lower in each of the last three measured weeks."
        out.append(rep)
    worst = next((v for v in ("drifting", "slipping", "steady") if any(r["status"] == v for r in out)), "not_enough_data")
    return {"verdict": worst, "summary": " ".join(r["summary"] for r in out if r["status"] == worst) or "No measured runs to compare.",
            "skills": out, "next_options": NEXT[worst]}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("runs", nargs="+", help="QG result files (qg.json)")
    ap.add_argument("--baseline", help="QG baseline file")
    ap.add_argument("--tolerance", type=float, help="points below the baseline that still count as steady (default: the baseline file's)")
    ap.add_argument("--skill")
    ap.add_argument("--first-run", action="store_true", help="use the first measured run when the baseline file has no score for a skill")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    try:
        load = lambda p: json.loads(Path(p).read_text(encoding="utf-8"))  # noqa: E731
        rep = detect(load(a.baseline) if a.baseline else None, [load(p) for p in a.runs], a.tolerance, a.skill, a.first_run)
    except (OSError, ValueError) as exc:
        ap.error(str(exc))
    if a.json:
        print(json.dumps(rep, indent=2))
    else:
        print(f"Summary: {rep['summary']}")
        for s in rep["skills"]:
            print(f"- {s['skill']}: {s['status'].replace('_', ' ')}; " + ", ".join(f"{w['week']}: {w['score']:g}" for w in s["weeks"]))
        print(f"Verdict: {rep['verdict'].replace('_', ' ').upper()}\nNext options:")
        print("\n".join(f"{i}. {o}" for i, o in enumerate(rep["next_options"], 1)))
    return 1 if rep["verdict"] == "drifting" else 0


if __name__ == "__main__":
    sys.exit(main())
