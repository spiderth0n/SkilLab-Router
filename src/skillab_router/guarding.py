"""Optional combine layer for Hallucination Guard: the check that runs after the output is built, before it is returned.

hallucination_guard.py is independent and knows nothing about the router. This module is the only place that connects
them: it collects the local facts (catalog, MCP tools, CLI commands, version), decides for one request whether the guard
runs, and attaches the report. The guard flags; it never rewrites the output, blocks it or changes its status.
"""
from __future__ import annotations

from typing import Any

from . import __version__
from . import hallucination_guard as guard


def plan(opt: bool | None = None) -> bool:
    """Whether the guard runs for one request. The per-request option wins, then the env var and config file (default off)."""
    return bool(guard.load_config()["enabled"]) if opt is None else bool(opt)


def _commands() -> dict[str, list[str]]:
    from typer.main import get_command

    from .cli import app

    cmds = getattr(get_command(app), "commands", {})
    return {name: [o for p in c.params for o in [*p.opts, *p.secondary_opts] if o.startswith("--")] for name, c in cmds.items()}


def facts(catalog: Any) -> dict[str, Any]:
    """Local facts from the loaded catalog plus this package's own MCP tools, commands and version. Nothing goes online."""
    from .mcp_server import TOOLS

    skills = {s.id: {"name": s.name, "tier": s.tier, "category": s.category, "version": s.version, "path": s.path} for s in catalog.skills}
    return guard.make_facts(skills, healers=len(catalog.healers()), tools=[t["name"] for t in TOOLS],
                            commands={"skillab-router": _commands()}, versions={"skillab-router": __version__})


def check_text(catalog: Any, text: str, strict: bool | None = None) -> dict[str, Any]:
    cfg = guard.load_config()
    return guard.check(text, facts(catalog), cfg["strict"] if strict is None else strict, cfg["ignore"], cfg["facts"])


def _routing_claims(catalog: Any, res: Any) -> list[dict[str, Any]]:
    out = []
    card = res.skill or {}
    for i, row in enumerate([card, *(res.candidates or [])]):
        sid = row.get("id")
        if not sid:
            continue
        s = catalog.by_id.get(sid)
        label = f"{'routed to' if i == 0 else 'candidate'} {sid} ({row.get('tier')})"
        if s is None:
            out.append(guard._claim("routing", label, "conflict", "not in the local catalog"))
        elif row.get("tier") and row["tier"] != s.tier:
            out.append(guard._claim("routing", label, "conflict", f"the local catalog lists it in {s.tier}", s.tier))
        elif i == 0:
            out.append(guard._claim("routing", label, "verified", "matches the local catalog"))
    return out


def review(catalog: Any, res: Any) -> Any:
    """Check one RouteResult and attach the report. A guard problem never breaks the reply, and is never reported as a pass."""
    try:
        cfg = guard.load_config()
        text = "\n".join([res.display or "", str((res.output or {}).get("summary") or ""), *map(str, res.next_options or [])])
        rep = check_text(catalog, text)
        rep = guard.report(_routing_claims(catalog, res) + rep["claims"], cfg["strict"])
    except Exception as exc:  # noqa: BLE001
        res.hallucination_guard = {"verdict": "error", "summary": f"The check could not run: {type(exc).__name__}."}
        res.notes = [*res.notes, "Hallucination Guard could not check this reply."]
        return res
    res.hallucination_guard = rep
    if rep["verdict"] == "flag":
        bad = [c["claim"] for c in rep["claims"] if c["status"] == "conflict" or (rep["strict"] and c["status"] == "unverified")]
        n = len(bad)
        res.notes = [*res.notes, f"Hallucination Guard flagged {n} claim{'s' if n > 1 else ''}: {', '.join(bad[:3])}{', ...' if n > 3 else ''}."]
        res.speech = f"Careful, {n} claim{'s' if n > 1 else ''} in this reply may be wrong. {res.speech}"
    return res
