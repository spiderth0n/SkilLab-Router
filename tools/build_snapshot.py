#!/usr/bin/env python3
"""Build the bundled catalog snapshot (src/skillab_router/data/catalog.json.gz) from a SkilLab-SKILLS checkout.

    python tools/build_snapshot.py ../SkilLab-SKILLS            # rebuild
    python tools/build_snapshot.py ../SkilLab-SKILLS --check    # fail if the snapshot is stale

Only the fields the router needs are kept, so the wheel stays small. SKILL.md bodies are not bundled; the
router reads them from a local checkout (SKILLAB_SKILLS_PATH), the SkilLab-SKILLS MCP server or GitHub.
"""

from __future__ import annotations

import argparse
import gzip
import json
import subprocess
import sys
from pathlib import Path

OUT = Path(__file__).resolve().parents[1] / "src" / "skillab_router" / "data" / "catalog.json.gz"
KEEP = ("id", "name", "tier", "category", "version", "path", "description", "origin", "license", "next_options")


def compact(skill: dict) -> dict:
    out = {k: skill[k] for k in KEEP if k in skill}
    out["triggers"] = skill.get("triggers") or {}
    out["speech"] = skill.get("speech") or {}
    entry = skill.get("entry_prompt") or {}
    out["entry_prompt"] = {"template": entry.get("template", "")}
    ins = skill.get("input_schema") or {}
    out["input_schema"] = {"required": ins.get("required", []),
                           "properties": {k: {"type": v.get("type", "string")} for k, v in (ins.get("properties") or {}).items()}}
    out["output_schema"] = {"required": (skill.get("output_schema") or {}).get("required", [])}
    out["failure_modes"] = [{"id": f.get("id")} for f in skill.get("failure_modes") or []]
    src = skill.get("source") or {}
    out["source"] = {k: src[k] for k in ("repo", "url", "license", "author") if k in src}
    return out


def build(root: Path) -> bytes:
    data = json.loads((root / "skills.manifest.json").read_text(encoding="utf-8"))
    try:
        commit = subprocess.check_output(["git", "-C", str(root), "rev-parse", "HEAD"], text=True).strip()
    except Exception:  # noqa: BLE001
        commit = "unknown"
    snap = {
        "name": data.get("name", "SkilLab-SKILLS"),
        "repo": data.get("repo", "https://github.com/spiderth0n/SkilLab-SKILLS"),
        "manifest_version": data.get("manifest_version"),
        "counts": data.get("counts"),
        "source_commit": commit,
        "generated_from": "skills.manifest.json",
        "skills": [compact(s) for s in data["skills"]],
    }
    raw = json.dumps(snap, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return gzip.compress(raw, mtime=0)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("skills_repo", type=Path)
    ap.add_argument("--check", action="store_true")
    args = ap.parse_args()
    blob = build(args.skills_repo)
    if args.check:
        current = OUT.read_bytes() if OUT.exists() else b""
        if gzip.decompress(current) != gzip.decompress(blob):
            print("snapshot is stale; run tools/build_snapshot.py", file=sys.stderr)
            return 1
        print("snapshot up to date")
        return 0
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_bytes(blob)
    print(f"wrote {OUT} ({len(blob)} bytes)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
