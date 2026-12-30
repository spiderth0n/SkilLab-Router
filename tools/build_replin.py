#!/usr/bin/env python3
"""Regenerate replin.manifest.json from the MCP tool list:  python tools/build_replin.py"""

import gzip
import json
from pathlib import Path

from skillab_router import __version__
from skillab_router.mcp_server import TOOLS

ROOT = Path(__file__).resolve().parents[1]


def main() -> None:
    tools = []
    for t in TOOLS:
        schema = t["inputSchema"]
        params = [{"name": k, "type": v.get("type", "string"), "description": v.get("description", k),
                   "required": k in schema.get("required", [])} for k, v in schema.get("properties", {}).items()]
        tools.append({"name": t["name"], "description": t["description"], "parameters": params})
    count = len(json.loads(gzip.decompress((ROOT / "src/skillab_router/data/catalog.json.gz").read_bytes()))["skills"])
    manifest = {"name": "skillab-router", "version": __version__,
                "description": f"SkilLab-Router: route requests to {count:,} SkilLab skills, run them, heal failures, speech-ready replies.",
                "transport": "stdio", "command": "skillab-router-mcp", "args": [],
                "env": {"SKILLAB_ROUTER_PROVIDER": "fake"}, "http": {"url": "http://127.0.0.1:8788/mcp"}, "tools": tools}
    (ROOT / "replin.manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
