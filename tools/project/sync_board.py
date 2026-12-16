#!/usr/bin/env python3
"""Sync the SkilLab quality gates onto GitHub Project 2 (users/spiderth0n/projects/2) using the local gh login.

No stored token: run this from a machine where 'gh auth status' shows the 'project' scope
(add it once with: gh auth refresh -s project). Nothing here runs in GitHub Actions.

What it does (idempotent):
  1. Reads the latest completed SkilLab-Router nightly.yml run on main -> Passing / Failing / Stale (older than 26 h).
  2. Reads the latest completed SkilLab-SKILLS golden-gate.yml run on main -> Passing / Failing (if the workflow exists).
  3. Makes sure Project 2 has a single-select field "Quality gate" (Passing, Failing, Stale).
  4. Makes sure the draft items "Nightly real-provider status" and "Golden-set gate status" exist, refreshes their
     body (status, run link, time) and sets their "Quality gate" value.
  5. Adds every open 'nightly-failure' issue from the four SkilLab repos to the project, with "Quality gate" = Failing.

Usage:
  python tools/project/sync_board.py            # apply
  python tools/project/sync_board.py --dry-run  # show what would change, change nothing
Prints one summary line at the end.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import subprocess
import sys

OWNER = "spiderth0n"
PROJECT = "2"
FIELD = "Quality gate"
OPTIONS = ("Passing", "Failing", "Stale")
MAX_AGE_H = 26
REPOS = ("SkilLab-Router", "SkilLab-SKILLS", "SkilLab-test", "SkilLab-hub")
TRACKERS = (
    {"title": "Nightly real-provider status", "repo": "SkilLab-Router", "workflow": "nightly.yml", "max_age_h": MAX_AGE_H},
    {"title": "Golden-set gate status", "repo": "SkilLab-SKILLS", "workflow": "golden-gate.yml", "max_age_h": None},
)


def gh(*args: str, check: bool = True) -> str:
    p = subprocess.run(["gh", *args], capture_output=True, text=True)
    if check and p.returncode != 0:
        raise SystemExit(f"gh {' '.join(args[:4])}... failed: {p.stderr.strip()[:400]}")
    return p.stdout


def gh_json(*args: str):
    out = gh(*args)
    return json.loads(out) if out.strip() else None


def latest_run(repo: str, workflow: str) -> dict | None:
    p = subprocess.run(["gh", "api", f"repos/{OWNER}/{repo}/actions/workflows/{workflow}/runs?branch=main&status=completed&per_page=1"],
                       capture_output=True, text=True)
    if p.returncode != 0:  # workflow does not exist (yet)
        return None
    runs = json.loads(p.stdout).get("workflow_runs") or []
    return runs[0] if runs else None


def gate_status(run: dict | None, max_age_h: int | None) -> tuple[str | None, str]:
    """The same rule as the required nightly-gate check (skillab-nightly-gate.yml)."""
    if not run:
        return None, "no completed run on main yet"
    updated = dt.datetime.fromisoformat(run["updated_at"].replace("Z", "+00:00"))
    age_h = (dt.datetime.now(dt.UTC) - updated).total_seconds() / 3600
    ist = updated.astimezone(dt.timezone(dt.timedelta(hours=5, minutes=30))).strftime("%Y-%m-%d %H:%M IST")
    if run["conclusion"] != "success":
        return "Failing", f"run {run['id']} ({run['event']}, {ist}) concluded {run['conclusion']}"
    if max_age_h is not None and age_h >= max_age_h:
        return "Stale", f"run {run['id']} passed but is {age_h:.0f} h old (limit {max_age_h} h)"
    return "Passing", f"run {run['id']} ({run['event']}) passed at {ist}, {age_h:.1f} h ago"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--dry-run", action="store_true", help="Show what would change; change nothing")
    a = ap.parse_args(argv)
    changes: list[str] = []

    def do(desc: str, *args: str) -> str:
        changes.append(desc)
        if a.dry_run:
            print(f"[dry-run] {desc}")
            return ""
        return gh(*args)

    proj = gh_json("project", "view", PROJECT, "--owner", OWNER, "--format", "json")
    pid = proj["id"]
    fields = gh_json("project", "field-list", PROJECT, "--owner", OWNER, "--format", "json")["fields"]
    field = next((f for f in fields if f["name"] == FIELD), None)
    if field is None:
        do(f"create field '{FIELD}'", "project", "field-create", PROJECT, "--owner", OWNER, "--name", FIELD,
           "--data-type", "SINGLE_SELECT", "--single-select-options", ",".join(OPTIONS))
        if not a.dry_run:
            field = next(f for f in gh_json("project", "field-list", PROJECT, "--owner", OWNER, "--format", "json")["fields"] if f["name"] == FIELD)
    opt = {o["name"]: o["id"] for o in (field or {}).get("options", [])}
    if field and set(OPTIONS) - set(opt):
        print(f"warning: field '{FIELD}' lacks options {sorted(set(OPTIONS) - set(opt))}; add them in the project settings", file=sys.stderr)

    items = gh_json("project", "item-list", PROJECT, "--owner", OWNER, "--format", "json", "--limit", "500")["items"]

    def field_value(item: dict) -> str | None:
        return item.get(FIELD[0].lower() + FIELD[1:]) or item.get(FIELD) or item.get("quality gate")

    def set_field(item_id: str, current: str | None, value: str, what: str) -> None:
        if current == value or not field or value not in opt:
            return
        do(f"set {what} -> {value}", "project", "item-edit", "--id", item_id, "--project-id", pid, "--field-id", field["id"],
           "--single-select-option-id", opt[value])

    summary = []
    for t in TRACKERS:
        status, detail = gate_status(latest_run(t["repo"], t["workflow"]), t["max_age_h"])
        summary.append(f"{t['title'].split()[0].lower()}={status or 'n/a'}")
        body = (f"Quality gate: {status or 'not yet run'}\n\n{t['repo']} {t['workflow']} on main: {detail}\n"
                f"Runs: https://github.com/{OWNER}/{t['repo']}/actions/workflows/{t['workflow']}\n\n"
                f"Synced by SkilLab-Router tools/project/sync_board.py (manual, local gh login). Rules: SkilLab-Router README, 'Quality gates'.")
        item = next((i for i in items if i.get("title") == t["title"]), None)
        if item is None:
            out = do(f"create draft item '{t['title']}'", "project", "item-create", PROJECT, "--owner", OWNER, "--title", t["title"], "--body", body, "--format", "json")
            if a.dry_run:
                continue
            item = json.loads(out)
            item.setdefault("content", {})["body"] = body
        content = item.get("content") or {}
        if content.get("body", "").split("Synced by")[0] != body.split("Synced by")[0] and content.get("id"):
            do(f"refresh '{t['title']}' body", "project", "item-edit", "--id", content["id"], "--title", t["title"], "--body", body)
        if status:
            set_field(item["id"], field_value(item), status, f"'{t['title']}'")

    issues = 0
    for repo in REPOS:
        for iss in gh_json("issue", "list", "-R", f"{OWNER}/{repo}", "--label", "nightly-failure", "--state", "open", "--json", "url,title") or []:
            issues += 1
            item = next((i for i in items if (i.get("content") or {}).get("url") == iss["url"]), None)
            if item is None:
                out = do(f"add issue {iss['url']}", "project", "item-add", PROJECT, "--owner", OWNER, "--url", iss["url"], "--format", "json")
                item = json.loads(out) if out else None
            if item:
                set_field(item["id"], field_value(item), "Failing", iss["url"])

    mode = "dry-run" if a.dry_run else "synced"
    print(f"{mode}: {', '.join(summary)}; open nightly-failure issues {issues}; {len(changes)} change(s) -> https://github.com/users/{OWNER}/projects/{PROJECT}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
