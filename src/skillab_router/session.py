"""Session state: conversation continuity across turns (what was asked, which skill ran, what it said).

The idea of carrying a compact session record between tool calls, so an agent can pick up where it left off,
is taken as a design reference from Ch1nyzzz/vibe-workflow-mcp. That project has no licence, so no code from it
is used here; this module is an independent implementation.
"""

from __future__ import annotations

import json
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


@dataclass
class Session:
    id: str
    created: float = field(default_factory=time.time)
    turns: list[dict[str, Any]] = field(default_factory=list)
    last_result: dict[str, Any] | None = None
    prefs: dict[str, Any] = field(default_factory=dict)

    @property
    def last_skill(self) -> str | None:
        for t in reversed(self.turns):
            if t.get("skill_id"):
                return t["skill_id"]
        return None

    def history_text(self, n: int = 3) -> str:
        rows = [t for t in self.turns if t.get("status") in ("ok", "healed", "degraded")][-n:]
        if not rows:
            return ""
        return "Earlier in this conversation:\n" + "\n".join(
            f"- User asked: {t['request'][:160]} -> {t.get('skill_id') or 'direct answer'}: {t.get('summary', '')[:200]}" for t in rows)

    def add_turn(self, result: dict[str, Any]) -> None:
        self.turns.append({"ts": time.time(), "request": result.get("request", ""), "status": result.get("status"),
                           "skill_id": (result.get("skill") or {}).get("id"), "summary": (result.get("output") or {}).get("summary", "")})
        self.turns = self.turns[-50:]
        if result.get("status") in ("ok", "healed", "degraded", "meta", "no_skill", "blocked"):
            self.last_result = result

    def to_dict(self) -> dict[str, Any]:
        return dict(self.__dict__)


class SessionStore:
    def __init__(self, directory: str | Path | None = None):
        self.dir = Path(directory) if directory else None
        if self.dir:
            self.dir.mkdir(parents=True, exist_ok=True)
        self._mem: dict[str, Session] = {}

    @staticmethod
    def new_id() -> str:
        return uuid.uuid4().hex[:12]

    def get(self, sid: str | None) -> Session:
        sid = sid or self.new_id()
        if sid in self._mem:
            return self._mem[sid]
        s = None
        if self.dir:
            p = self.dir / f"{_safe(sid)}.json"
            if p.is_file():
                s = Session(**json.loads(p.read_text(encoding="utf-8")))
        s = s or Session(id=sid)
        self._mem[sid] = s
        return s

    def save(self, s: Session) -> None:
        self._mem[s.id] = s
        if self.dir:
            (self.dir / f"{_safe(s.id)}.json").write_text(json.dumps(s.to_dict(), ensure_ascii=False), encoding="utf-8")

    def list(self) -> list[str]:
        ids = set(self._mem)
        if self.dir:
            ids |= {p.stem for p in self.dir.glob("*.json")}
        return sorted(ids)


def _safe(sid: str) -> str:
    return "".join(c if c.isalnum() or c in "-_" else "_" for c in sid)[:80]
