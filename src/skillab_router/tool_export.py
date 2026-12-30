"""Export the Router's live MCP tool registry.

The MCP server's tools/list response is the only authority. tools.manifest.json is a generated snapshot of it.

    skillab-router tools --json
    skillab-router tools --write tools.manifest.json
    skillab-router tools --check tools.manifest.json
"""

from __future__ import annotations

import argparse
import copy
import json
import sys
from pathlib import Path
from typing import Any

NOTICE = "Generated from the Router MCP tools/list response; do not edit."

# Naming differences only. Every referenced door is verified against the registered HTTP routes and CLI commands.
# New tools are always exposed through the generic HTTP and CLI doors and never depend on this mapping.
_HTTP_ALIASES: dict[str, str] = {
    "route_request": "POST /v1/route",
    "ved_ask": "POST /v1/ved",
    "resume_session": "POST /v1/sessions/{session_id}/resume",
    "classify_intent": "POST /v1/classify",
    "search_skills": "GET /v1/skills",
    "list_skills": "GET /v1/skills",
    "get_skill": "GET /v1/skills/{skill_id}",
    "list_healers": "GET /v1/healers",
    "heal_skill": "POST /v1/sentinel/heal",
    "speak": "POST /v1/speech",
    "audit_log_query": "GET /v1/audit-log",
    "p_delay": "POST /v1/p-delay/resolve",
    "router_info": "GET /v1/info",
}
_CLI_ALIASES: dict[str, str] = {
    "route_request": "route",
    "ved_ask": "ved",
    "resume_session": "resume",
    "classify_intent": "classify",
    "search_skills": "skills",
    "list_skills": "skills",
    "get_skill": "show",
    "list_healers": "healers",
    "sentinel_check": "check",
    "heal_skill": "heal",
    "sentinel_queue": "queue",
    "audit_log_query": "audit-log",
    "audit_log_verify": "audit-log",
    "style_twin_dashboard": "style-twin",
    "style_twin_review": "style-twin",
    "style_twin_package": "style-twin",
    "router_info": "info",
}


def export_tools() -> dict[str, Any]:
    """Return the current MCP tools and the HTTP and CLI doors that expose them, without running any tool."""
    import typer

    from . import cli
    from .api import create_app
    from .mcp_server import Server

    server = Server(object())  # listing tools never initializes or uses a Router
    live: list[dict[str, Any]] = []
    params: dict[str, Any] = {}
    seen: set[str] = set()
    while True:
        reply = server.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": params})
        if not reply or "result" not in reply:
            raise RuntimeError("MCP tools/list did not return a tool list")
        live.extend(copy.deepcopy(reply["result"]["tools"]))
        cursor = reply["result"].get("nextCursor")
        if not cursor:
            break
        if cursor in seen:
            raise RuntimeError("MCP tools/list returned a repeated cursor")
        seen.add(cursor)
        params = {"cursor": cursor}

    # This app exists only to inspect registered routes; it is never served.
    app = create_app(router=object(), token="inspection-only")
    http: dict[str, str] = {}
    for route in app.routes:
        if getattr(route, "deprecated", False):
            continue
        path = getattr(route, "path", "")
        for method in sorted(getattr(route, "methods", None) or []):
            if method not in ("HEAD", "OPTIONS"):
                door = f"{method} {path}"
                http[door] = path
    commands = typer.main.get_command(cli.app).commands  # type: ignore[attr-defined]
    mcp_command = commands.get("mcp")
    cli_generic = mcp_command is not None and any("--once" in (p.opts or []) for p in mcp_command.params)

    tools = []
    names: set[str] = set()
    for tool in live:
        name = tool["name"]
        if name in names:
            raise RuntimeError(f"duplicate MCP tool name: {name}")
        names.add(name)
        alias = _HTTP_ALIASES.get(name)
        dedicated_http = [
            door for door, path in http.items()
            if door == alias or (path.startswith("/v1/") and path[4:].replace("-", "_").replace("/", "_") == name)
        ]
        cli_names = [n for n in dict.fromkeys([name.replace("_", "-"), _CLI_ALIASES.get(name, "")]) if n in commands]
        entry = dict(tool)
        entry["parity"] = {
            "http": {
                "mcp": "POST /mcp" if "POST /mcp" in http else None,
                "dedicated": dedicated_http,
            },
            "cli": {
                "mcp": f"skillab-router mcp --once {name} --args JSON" if cli_generic else None,
                "dedicated": [f"skillab-router {n}" for n in cli_names],
            },
        }
        tools.append(entry)
    return {"schema_version": 1, "generated": True, "notice": NOTICE, "server": "skillab-router",
            "count": len(tools), "tools": tools}


def render(data: dict[str, Any]) -> str:
    return json.dumps(data, indent=2, ensure_ascii=False) + "\n"


def write_manifest(path: Path, data: dict[str, Any]) -> None:
    path.write_text(render(data), encoding="utf-8", newline="\n")


def matches(path: Path, data: dict[str, Any]) -> bool:
    # Git may check the file out with CRLF on Windows.
    normalized = path.read_bytes().replace(b"\r\n", b"\n") if path.is_file() else b""
    return normalized == render(data).encode("utf-8")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--write", type=Path)
    ap.add_argument("--check", type=Path)
    a = ap.parse_args(argv)
    data = export_tools()
    if a.write and a.check:
        ap.error("use either --write or --check")
    if a.write:
        write_manifest(a.write, data)
    elif a.check:
        if not matches(a.check, data):
            print(f"{a.check} differs from the live MCP registry; run: skillab-router tools --write {a.check}", file=sys.stderr)
            return 1
        print(f"{a.check} matches the live MCP registry ({data['count']} tools)")
    else:
        sys.stdout.write(render(data))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
