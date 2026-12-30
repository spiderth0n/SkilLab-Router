#!/usr/bin/env python3
"""Local audit log used by SkilLab-Router: a copy of the audit-log Sentinel skill's script
(skills/sentinel/security/audit-log/scripts/audit_log.py in SkilLab-SKILLS), same format and same files.


Append-only JSONL logs of skill executions, routing decisions, heal attempts and outcomes, MalSkill and
quarantine verdicts, kept on this machine only. Standard library only; no network, no telemetry.

    python scripts/audit_log.py record --event skill_execution --skill invoice-drafting --outcome ok [--field k=v ...]
    python scripts/audit_log.py query [--event E] [--skill S] [--outcome O] [--source X] [--since ISO] [--until ISO] [--limit N]
    python scripts/audit_log.py export --format json|csv [--out FILE] [same filters]
    python scripts/audit_log.py verify          # check the hash chain (tamper evidence)
    python scripts/audit_log.py status          # where the log is, size, entries, retention settings
    python scripts/audit_log.py prune           # apply rotation and retention now

Location: $SKILLAB_AUDIT_LOG_DIR, else the per-user data dir (Linux ~/.local/share/skillab/audit,
macOS ~/Library/Application Support/skillab/audit, Windows %LOCALAPPDATA%\\skillab\\audit).
Turn logging off with SKILLAB_AUDIT_LOG=off. Also usable as a Python library: `import audit_log; audit_log.record(...)`.
"""

from __future__ import annotations

import argparse
import csv
import datetime as _dt
import hashlib
import io
import json
import os
import re
import sys
import time
from pathlib import Path
from typing import Any

VERSION = "1.0.0"
EVENTS = ("skill_execution", "routing_decision", "heal_attempt", "heal_outcome", "malskill_verdict", "quarantine",
          "style_twin_consent_granted", "style_twin_consent_revoked", "style_twin_profile_generated", "style_twin_reviewed",
          "style_twin_package_requested", "other")
ACTIVE = "audit.jsonl"
GENESIS = "0" * 64
REDACTED = "[REDACTED]"

SECRET_KEY = re.compile(r"(pass(word|wd)?|secret|token|api[_-]?key|apikey|auth(orization)?|credential|private[_-]?key|"
                        r"access[_-]?key|session[_-]?key|cookie|bearer)", re.I)
SECRET_PATTERNS = [
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{16,}\b"),
    re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b"),
    re.compile(r"\bsk-[A-Za-z0-9_-]{16,}\b"),
    re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}\b"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"\bAIza[0-9A-Za-z_-]{30,}\b"),
    re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b"),
    re.compile(r"(?i)\b(bearer|basic)\s+[A-Za-z0-9._~+/=-]{8,}"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?(-----END [A-Z ]*PRIVATE KEY-----|$)"),
]
ASSIGNED = re.compile(r"(?i)\b(password|passwd|secret|token|api[_-]?key|apikey|access[_-]?key)\b(\s*[:=]\s*|\s+is\s+)"
                      r"(['\"]?)([^\s'\",;]{3,})\3")


def _env_num(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, default))
    except ValueError:
        return default


def enabled() -> bool:
    return os.environ.get("SKILLAB_AUDIT_LOG", "on").strip().lower() not in ("0", "off", "false", "no", "disabled")


def log_dir() -> Path:
    env = os.environ.get("SKILLAB_AUDIT_LOG_DIR")
    if env:
        return Path(env).expanduser()
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    elif sys.platform == "darwin":
        base = str(Path.home() / "Library" / "Application Support")
    else:
        base = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    return Path(base) / "skillab" / "audit"


# ------------------------------------------------------------------ redaction

def redact_text(text: str) -> str:
    for pat in SECRET_PATTERNS:
        text = pat.sub(REDACTED, text)
    return ASSIGNED.sub(lambda m: f"{m.group(1)}{m.group(2)}{REDACTED}", text)


def redact(value: Any, key: str = "") -> Any:
    if key and SECRET_KEY.search(key) and not isinstance(value, bool):
        return REDACTED
    if isinstance(value, str):
        return redact_text(value)
    if isinstance(value, dict):
        return {str(k): redact(v, str(k)) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [redact(v) for v in value]
    return value


# ------------------------------------------------------------------ locking and files

class _Lock:
    """Cross-process lock so concurrent writers keep the hash chain in order."""

    def __init__(self, path: Path, timeout: float = 10.0):
        self.path, self.timeout, self.fh = path, timeout, None

    def __enter__(self):
        self.fh = open(self.path, "a+b")
        deadline = time.monotonic() + self.timeout
        while True:
            try:
                if os.name == "nt":
                    import msvcrt
                    self.fh.seek(0)
                    msvcrt.locking(self.fh.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(self.fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                return self
            except OSError:
                if time.monotonic() > deadline:
                    raise TimeoutError(f"audit log is locked: {self.path}") from None
                time.sleep(0.02)

    def __exit__(self, *exc):
        try:
            if os.name == "nt":
                import msvcrt
                self.fh.seek(0)
                msvcrt.locking(self.fh.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.fh.fileno(), fcntl.LOCK_UN)
        finally:
            self.fh.close()


def _files(d: Path) -> list[Path]:
    """Rotated files oldest first, then the active file."""
    rotated = sorted(d.glob("audit-*.jsonl"))
    active = d / ACTIVE
    return rotated + ([active] if active.exists() else [])


def _read(path: Path) -> list[dict[str, Any]]:
    out = []
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if line:
                try:
                    out.append(json.loads(line))
                except json.JSONDecodeError:
                    out.append({"_corrupt": line[:200]})
    return out


def _canonical(entry: dict[str, Any]) -> bytes:
    return json.dumps({k: v for k, v in entry.items() if k != "hash"}, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False).encode("utf-8")


def _entry_hash(entry: dict[str, Any]) -> str:
    return hashlib.sha256(_canonical(entry)).hexdigest()


def _now() -> _dt.datetime:
    return _dt.datetime.now(_dt.UTC)


def _parse_ts(s: str) -> _dt.datetime | None:
    try:
        t = _dt.datetime.fromisoformat(s.replace("Z", "+00:00"))
        return t if t.tzinfo else t.replace(tzinfo=_dt.UTC)
    except (ValueError, AttributeError):
        return None


def _last_entry(d: Path) -> dict[str, Any] | None:
    for p in reversed(_files(d)):
        rows = _read(p)
        if rows:
            return rows[-1]
    return None


# ------------------------------------------------------------------ rotation and retention

def maintain(d: Path, force_rotate: bool = False) -> dict[str, Any]:
    """Rotate the active file by size, and drop rotated files past the age or total-size limits."""
    max_bytes = int(_env_num("SKILLAB_AUDIT_MAX_BYTES", 5 * 1024 * 1024))
    max_days = _env_num("SKILLAB_AUDIT_RETENTION_DAYS", 90)
    max_total = int(_env_num("SKILLAB_AUDIT_MAX_TOTAL_BYTES", 50 * 1024 * 1024))
    active = d / ACTIVE
    rotated = []
    if active.exists() and active.stat().st_size > 0 and (force_rotate or active.stat().st_size >= max_bytes):
        stamp = _now().strftime("%Y%m%dT%H%M%S%fZ")
        target = d / f"audit-{stamp}.jsonl"
        os.replace(active, target)
        rotated.append(target.name)
    removed = []
    cutoff = _now() - _dt.timedelta(days=max_days)
    for p in sorted(d.glob("audit-*.jsonl")):
        rows = _read(p)
        last = _parse_ts(rows[-1].get("ts", "")) if rows and isinstance(rows[-1], dict) else None
        if max_days > 0 and last and last < cutoff:
            p.unlink()
            removed.append(p.name)
    files = _files(d)
    total = sum(p.stat().st_size for p in files)
    for p in sorted(d.glob("audit-*.jsonl")):
        if total <= max_total:
            break
        total -= p.stat().st_size
        p.unlink()
        removed.append(p.name)
    return {"rotated": rotated, "removed": removed}


# ------------------------------------------------------------------ public API

def record(event: str, *, source: str = "cli", skill: str | None = None, outcome: str | None = None,
           session: str | None = None, details: dict[str, Any] | None = None, directory: str | Path | None = None,
           **fields: Any) -> dict[str, Any] | None:
    """Append one redacted, hash-chained entry. Returns the entry, or None when logging is off."""
    if not enabled():
        return None
    d = Path(directory).expanduser() if directory else log_dir()
    d.mkdir(parents=True, exist_ok=True)
    det = dict(details or {})
    det.update(fields)
    from .watching import scrub_for_log  # the one difference with the skill's script: PII Scrubber runs before the write

    det = scrub_for_log(det)
    with _Lock(d / ".audit.lock"):
        maintain(d)
        last = _last_entry(d)
        entry: dict[str, Any] = {
            "seq": (int(last.get("seq", 0)) + 1) if last else 1,
            "ts": _now().isoformat(timespec="milliseconds").replace("+00:00", "Z"),
            "event": event if event in EVENTS else "other",
            "source": source,
        }
        if event not in EVENTS:
            det.setdefault("event_name", event)
        if skill:
            entry["skill"] = skill
        if outcome:
            entry["outcome"] = outcome
        if session:
            entry["session"] = session
        if det:
            entry["details"] = det
        entry = redact(entry)
        entry["prev_hash"] = last.get("hash", GENESIS) if last else GENESIS
        entry["hash"] = _entry_hash(entry)
        with open(d / ACTIVE, "a", encoding="utf-8", newline="\n") as fh:
            fh.write(json.dumps(entry, ensure_ascii=False, sort_keys=True) + "\n")
            fh.flush()
            os.fsync(fh.fileno())
    return entry


def entries(directory: str | Path | None = None) -> list[dict[str, Any]]:
    d = Path(directory).expanduser() if directory else log_dir()
    out: list[dict[str, Any]] = []
    if d.exists():
        for p in _files(d):
            out += _read(p)
    return out


def query(*, event: str | None = None, skill: str | None = None, outcome: str | None = None, source: str | None = None,
           since: str | None = None, until: str | None = None, text: str | None = None, limit: int | None = None,
           directory: str | Path | None = None) -> list[dict[str, Any]]:
    rows = entries(directory)
    t0, t1 = (_parse_ts(since) if since else None), (_parse_ts(until) if until else None)

    def keep(r: dict[str, Any]) -> bool:
        if event and r.get("event") != event:
            return False
        if skill and r.get("skill") != skill:
            return False
        if outcome and r.get("outcome") != outcome:
            return False
        if source and r.get("source") != source:
            return False
        ts = _parse_ts(r.get("ts", ""))
        if t0 and (ts is None or ts < t0):
            return False
        if t1 and (ts is None or ts > t1):
            return False
        if text and text.lower() not in json.dumps(r, ensure_ascii=False).lower():
            return False
        return True

    rows = [r for r in rows if keep(r)]
    return rows[-limit:] if limit else rows


def export(rows: list[dict[str, Any]], fmt: str = "json") -> str:
    if fmt == "json":
        return json.dumps(rows, indent=2, ensure_ascii=False)
    if fmt != "csv":
        raise ValueError("format must be json or csv")
    cols = ["seq", "ts", "event", "source", "skill", "outcome", "session", "details", "prev_hash", "hash"]
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=cols, extrasaction="ignore", lineterminator="\n")
    w.writeheader()
    for r in rows:
        row = dict(r)
        if isinstance(row.get("details"), (dict, list)):
            row["details"] = json.dumps(row["details"], ensure_ascii=False, sort_keys=True)
        w.writerow(row)
    return buf.getvalue()


def verify(directory: str | Path | None = None) -> dict[str, Any]:
    """Walk the hash chain. Reports edited, reordered, inserted or removed entries (and retention gaps)."""
    d = Path(directory).expanduser() if directory else log_dir()
    rows = entries(d)
    problems = []
    prev_hash, prev_seq = None, None
    for i, r in enumerate(rows):
        if "_corrupt" in r:
            problems.append({"index": i, "problem": "unreadable line"})
            continue
        if r.get("hash") != _entry_hash(r):
            problems.append({"seq": r.get("seq"), "problem": "entry was changed after it was written"})
        if prev_hash is None:
            if r.get("prev_hash") != GENESIS:
                problems.append({"seq": r.get("seq"), "problem": "first kept entry does not start the chain "
                                 "(older entries removed by retention, or the start of the log was deleted)"})
        else:
            if r.get("prev_hash") != prev_hash:
                problems.append({"seq": r.get("seq"), "problem": "chain broken: an entry was removed, inserted or reordered"})
            if prev_seq is not None and r.get("seq") != prev_seq + 1:
                problems.append({"seq": r.get("seq"), "problem": f"sequence jumps from {prev_seq}"})
        prev_hash, prev_seq = r.get("hash"), r.get("seq")
    return {"ok": not problems, "entries": len(rows), "files": [p.name for p in _files(d)] if d.exists() else [],
            "last_hash": prev_hash, "problems": problems,
            "next_options": ["query the log by event or skill", "export the log as JSON or CSV for an audit"]}


def status(directory: str | Path | None = None) -> dict[str, Any]:
    d = Path(directory).expanduser() if directory else log_dir()
    files = _files(d) if d.exists() else []
    rows = entries(d)
    by_event: dict[str, int] = {}
    for r in rows:
        by_event[r.get("event", "?")] = by_event.get(r.get("event", "?"), 0) + 1
    return {"enabled": enabled(), "log_dir": str(d), "files": [p.name for p in files],
            "bytes": sum(p.stat().st_size for p in files), "entries": len(rows), "by_event": by_event,
            "retention": {"max_bytes": int(_env_num("SKILLAB_AUDIT_MAX_BYTES", 5 * 1024 * 1024)),
                          "retention_days": _env_num("SKILLAB_AUDIT_RETENTION_DAYS", 90),
                          "max_total_bytes": int(_env_num("SKILLAB_AUDIT_MAX_TOTAL_BYTES", 50 * 1024 * 1024))},
            "network": "none: logs stay on this machine",
            "next_options": ["query --event heal_attempt", "verify the hash chain", "export --format csv --out audit.csv"]}


# ------------------------------------------------------------------ CLI

def _filters(p: argparse.ArgumentParser) -> None:
    p.add_argument("--event", choices=EVENTS)
    p.add_argument("--skill")
    p.add_argument("--outcome")
    p.add_argument("--source")
    p.add_argument("--since", help="ISO time, e.g. 2026-12-01 or 2026-12-01T00:00:00Z")
    p.add_argument("--until")
    p.add_argument("--text", help="substring match anywhere in the entry")
    p.add_argument("--limit", type=int)


def _q(a: argparse.Namespace) -> list[dict[str, Any]]:
    return query(event=a.event, skill=a.skill, outcome=a.outcome, source=a.source, since=a.since, until=a.until,
                 text=a.text, limit=a.limit, directory=a.dir)


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
        except Exception:  # noqa: BLE001
            pass
    ap = argparse.ArgumentParser(description="SkilLab local audit log: record, query, export, verify. Logs stay on this machine.")
    ap.add_argument("--dir", help="log folder (default: $SKILLAB_AUDIT_LOG_DIR or the per-user data dir)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("record", help="append one event")
    r.add_argument("--event", required=True, help=", ".join(EVENTS))
    r.add_argument("--source", default="cli")
    r.add_argument("--skill")
    r.add_argument("--outcome")
    r.add_argument("--session")
    r.add_argument("--field", action="append", default=[], metavar="KEY=VALUE", help="extra detail (repeatable)")
    r.add_argument("--details", help="extra details as a JSON object")
    q = sub.add_parser("query", help="filter entries (JSON output)")
    _filters(q)
    e = sub.add_parser("export", help="export filtered entries for an audit")
    _filters(e)
    e.add_argument("--format", choices=("json", "csv"), default="json")
    e.add_argument("--out", help="write to this file instead of stdout")
    sub.add_parser("verify", help="check the hash chain")
    sub.add_parser("status", help="location, size, counts and retention settings")
    sub.add_parser("prune", help="apply rotation and retention now")
    a = ap.parse_args(argv)

    if a.cmd == "record":
        det = json.loads(a.details) if a.details else {}
        for f in a.field:
            k, _, v = f.partition("=")
            det[k] = v
        entry = record(a.event, source=a.source, skill=a.skill, outcome=a.outcome, session=a.session, details=det,
                       directory=a.dir)
        if entry is None:
            print(json.dumps({"recorded": False, "reason": "logging is off (SKILLAB_AUDIT_LOG=off)"}))
        else:
            print(json.dumps({"recorded": True, "entry": entry,
                              "next_options": ["verify the hash chain", "query --event " + entry["event"]]}, indent=2))
        return 0
    if a.cmd == "query":
        rows = _q(a)
        print(json.dumps({"count": len(rows), "entries": rows,
                          "next_options": ["export --format csv --out audit.csv", "verify the hash chain"]}, indent=2,
                         ensure_ascii=False))
        return 0
    if a.cmd == "export":
        text = export(_q(a), a.format)
        if a.out:
            Path(a.out).write_text(text, encoding="utf-8", newline="\n")
            print(json.dumps({"written": a.out, "format": a.format}))
        else:
            sys.stdout.write(text)
        return 0
    if a.cmd == "verify":
        res = verify(a.dir)
        print(json.dumps(res, indent=2))
        return 0 if res["ok"] else 1
    if a.cmd == "status":
        print(json.dumps(status(a.dir), indent=2))
        return 0
    if a.cmd == "prune":
        d = Path(a.dir).expanduser() if a.dir else log_dir()
        d.mkdir(parents=True, exist_ok=True)
        with _Lock(d / ".audit.lock"):
            print(json.dumps(maintain(d)))
        return 0
    return 2


if __name__ == "__main__":
    sys.exit(main())
