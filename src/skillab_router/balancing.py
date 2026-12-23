"""Combine layer for Balance: where the Router and the style-twin package step use it.

balance.py is independent and knows nothing about the router. This module looks up tiers in the catalog, decides for one
request whether Balance runs, and names skills that would fill the gap. Before a skill runs, Balance only advises. In the
package step it is mandatory: the on/off switch does not apply there, and a "refuse" verdict stops the package.
"""
from __future__ import annotations

from typing import Any

from . import balance


def plan(opt: bool | None = None) -> bool:
    """Whether Balance runs for one request. The per-request option wins, then the env var and config file (default off)."""
    return bool(balance.load_config()["enabled"]) if opt is None else bool(opt)


def suggest(catalog: Any, rep: dict[str, Any], ids: list[str], query: str = "", limit: int = 3) -> dict[str, list[str]]:
    """Up to `limit` catalog skills per missing tier, ranked by how well they fit the request and the skills already chosen."""
    query = " ".join([query, *(catalog.by_id[i].name for i in ids if i in catalog.by_id)]).strip()
    out = {}
    for tier in rep["corrective_mix"]["add"]:
        hits = catalog.search(query, limit=limit + len(ids), tier=tier) if query else []
        out[tier] = [h.skill.id for h in hits if h.skill.id not in ids][:limit]
    return {t: v for t, v in out.items() if v}


def check(catalog: Any, ids: list[str] | None = None, mix: dict[str, int] | None = None, profile: Any = None,
          overrides: dict[str, Any] | None = None, query: str = "") -> dict[str, Any]:
    """Judge skills by id (a repeated id counts once), a plain mix of skills per tier, or both together."""
    ids = list(dict.fromkeys(ids or []))
    counts = dict(mix or {})
    for i in ids:
        tier = catalog.get(i).tier
        counts[tier] = counts.get(tier, 0) + 1
    rep = balance.evaluate(counts, profile, balance.load_config(overrides))
    return {**rep, "skills": ids, "suggested_skills": suggest(catalog, rep, ids, query)}


def before_run(router: Any, session_id: str, request: str, skill: Any, opt: bool | None) -> dict[str, Any] | None:
    """Judge the next skill together with the skills this session used recently. Advice only: a problem never stops the reply."""
    try:
        if skill is None or not plan(opt):
            return None
        used = [t["skill_id"] for t in router.sessions.get(session_id).turns if t.get("skill_id") in router.catalog.by_id]
        recent = [i for i in dict.fromkeys(reversed(used)) if i != skill.id][:balance.load_config()["window"]]
        return check(router.catalog, [*reversed(recent), skill.id], profile=router._style_profile(), query=request)
    except Exception as exc:  # noqa: BLE001
        return {"verdict": "error", "summary": f"Balance could not run: {exc}"}


def note(rep: dict[str, Any] | None) -> str | None:
    """The line to add to a reply, or None when there is nothing to say."""
    if not rep or rep["verdict"] in ("balanced", "not_judged"):
        return None
    ids = [i for v in (rep.get("suggested_skills") or {}).values() for i in v[:1]]
    return f"Balance: {rep['summary']}" + (f" Try {', '.join(ids)}." if ids else "")
