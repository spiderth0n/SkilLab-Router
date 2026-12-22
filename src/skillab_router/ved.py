"""Ved integration (formerly called Friday): an adapter for voice turns, config snippets for the Ved voice assistant's MCP loader, and a TTS client.

Ved, the voice-assistant segment (formerly called Friday in SkilLab; the assistant lives at
https://github.com/spiderth0n/SkilLab-Ved and is based on Open Ultron / OpenJarvis), loads external MCP servers
from the [tools.mcp] section of its config.toml (stdio "command"/"args" or Streamable HTTP "url"/"token") and
wraps every discovered tool as a native agent tool. That is the supported way to plug the router in, with no
change to the assistant's code. It also exposes an OpenAI-compatible /v1/chat/completions endpoint (usable as the
router's model with provider "ved:<model>" (alias "friday:<model>")) and /v1/speech/synthesize for text-to-speech.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import sys
import urllib.request
from dataclasses import dataclass, field
from typing import Any

WAKE = re.compile(r"^\s*(hey\s+|ok\s+|okay\s+)?(?:friday|ved)[\s,.:!-]+", re.I)


@dataclass
class VedReply:
    speak: str
    display: str
    suggestions: list[str]
    session_id: str
    status: str
    needs_input: bool = False
    skill: dict[str, Any] | None = None
    healed: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return dict(self.__dict__)

    def as_text(self) -> str:
        """Compact plain text for Ved's agent: it reads SAY aloud and can show DETAILS."""
        lines = [f"SAY: {self.speak}", f"SESSION: {self.session_id}", f"STATUS: {self.status}"]
        if self.skill:
            lines.append(f"SKILL: {self.skill.get('id')} ({self.skill.get('tier')}/{self.skill.get('category')})")
        if self.healed:
            lines.append("HEALED: " + "; ".join(self.healed))
        lines.append("OPTIONS: " + " | ".join(f"{i}. {s}" for i, s in enumerate(self.suggestions, 1)))
        lines += ["DETAILS:", self.display]
        return "\n".join(lines)


class VedAdapter:
    """One voice turn in, one reply out. Answers a pending clarifying question when the session has one."""

    def __init__(self, router: Any):
        self.router = router

    @staticmethod
    def clean(text: str) -> str:
        return WAKE.sub("", text or "").strip()

    @staticmethod
    def looks_like_answer(text: str, payload: dict[str, Any]) -> bool:
        t = text.lower()
        if len(t.split()) <= 6:
            return True
        names = [c["name"].lower() for c in payload.get("choices", [])] + [c["id"] for c in payload.get("choices", [])]
        return bool(re.search(r"\b(first|second|third|one|two|three|yes|no|cancel|never ?mind)\b", t)) or any(n in t for n in names)

    def handle(self, text: str, session_id: str | None = None, context: str = "") -> VedReply:
        text = self.clean(text)
        session_id = session_id or os.environ.get("SKILLAB_ROUTER_VED_SESSION") or os.environ.get("SKILLAB_ROUTER_FRIDAY_SESSION", "friday")
        pending = self.router.pending(session_id)
        if pending and self.looks_like_answer(text, pending):
            res = self.router.resume(session_id, text)
        else:
            res = self.router.route(text, session_id=session_id, context=context)
        healed = [f"{h['cls']} via {h['healer']['id']}" for h in res.sentinel.get("heals", [])] if res.sentinel else []
        return VedReply(speak=res.speech, display=res.display, suggestions=res.next_options, session_id=res.session_id,
                           status=res.status, needs_input=res.status == "needs_input", skill=res.skill, healed=healed)


def mcp_server_entry(mode: str = "stdio", url: str = "http://localhost:8788/mcp", token: str | None = None,
                     provider: str | None = None) -> dict[str, Any]:
    """One server object for Ved's [tools.mcp] servers list."""
    if mode == "http":
        entry: dict[str, Any] = {"name": "skillab-router", "url": url}
        if token:
            entry["token"] = token
        return entry
    exe = shutil.which("skillab-router-mcp")
    entry = {"name": "skillab-router", "command": exe or sys.executable,
             "args": [] if exe else ["-m", "skillab_router.mcp_server"]}
    if provider:
        entry["env"] = {"SKILLAB_ROUTER_PROVIDER": provider}
    entry["include_tools"] = ["ved_ask", "route_request", "resume_session", "search_skills", "sentinel_check", "list_healers"]
    return entry


def ved_config_toml(mode: str = "stdio", url: str = "http://localhost:8788/mcp", token: str | None = None) -> str:
    servers = json.dumps([mcp_server_entry(mode, url, token)])
    return f"[tools.mcp]\nenabled = true\nservers = '{servers}'\n"


class VedClient:
    """Talks to a running Ved (voice assistant) server: health and text-to-speech. Uses the Bearer key its .env generates."""

    def __init__(self, base_url: str | None = None, api_key: str | None = None, timeout: float = 60.0):
        self.base_url = (base_url or os.environ.get("VED_BASE_URL") or os.environ.get("FRIDAY_BASE_URL", "http://localhost:8000")).rstrip("/")
        self.api_key = api_key or os.environ.get("VED_API_KEY") or os.environ.get("FRIDAY_API_KEY")
        self.timeout = timeout

    def _req(self, path: str, body: dict | None = None) -> urllib.request.Request:
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        data = json.dumps(body).encode("utf-8") if body is not None else None
        return urllib.request.Request(self.base_url + path, data=data, headers=headers, method="POST" if body is not None else "GET")

    def tts_health(self) -> dict[str, Any]:
        with urllib.request.urlopen(self._req("/v1/speech/tts/health"), timeout=self.timeout) as r:  # noqa: S310
            return json.loads(r.read().decode("utf-8"))

    def synthesize(self, text: str, voice_id: str | None = None) -> bytes:
        body: dict[str, Any] = {"text": text}
        if voice_id:
            body["voice_id"] = voice_id
        with urllib.request.urlopen(self._req("/v1/speech/synthesize", body), timeout=self.timeout) as r:  # noqa: S310
            return r.read()


# Deprecated names from when this segment was called Friday; kept so existing imports keep working.
FridayReply = VedReply
FridayAdapter = VedAdapter
FridayClient = VedClient
friday_config_toml = ved_config_toml
