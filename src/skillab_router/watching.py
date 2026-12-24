"""Where the Router uses its four watching Sentinels: Rate-limit Guardian, PII Scrubber, Cost Sentinel and Drift Detector.

Each of them is a standalone script, the same file as the skill's own, and knows nothing about the Router. This module
connects them. Every model call of a Router goes through WatchedProvider, which
  1. asks Rate-limit Guardian first, when a session quota is set (P-Delay does the waiting, a stop means no call),
  2. lets PII Scrubber replace personal data when the provider is not on this computer, and puts it back in the reply,
  3. notes the token counts the provider reports. A call without a count is noted as unmeasured, never estimated.
Cost Sentinel then compares the finished request with the earlier ones in the local audit log.
"""
from __future__ import annotations

import ipaddress
import json
import math
import os
import threading
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from . import cost_sentinel, pdelay, rate_limit_guardian
from .pii_scrubber import Scrubber, scrub
from .providers import Completion, ProviderError

DEFAULTS: dict[str, Any] = {"session_quota": None, "warn": rate_limit_guardian.WARN, "max_delay_ms": rate_limit_guardian.MAX_DELAY_MS,
                            "scrub": True, "names": [], "cost": False, "prices": {}, "cost_factor": cost_sentinel.FACTOR,
                            "cost_min_history": cost_sentinel.MIN_HISTORY}
OFF, ON = ("0", "off", "false", "no"), ("1", "on", "true", "yes")
HISTORY = 200   # how many earlier runs of a skill Cost Sentinel looks at


class RateLimited(ProviderError):
    """Rate-limit Guardian stopped the call before it was made."""


def config_path() -> Path:
    return Path(os.environ.get("SKILLAB_WATCH_CONFIG") or Path.home() / ".skillab" / "watch.json").expanduser()


def load_config() -> dict[str, Any]:
    """Defaults, then the config file, then the environment. A bad value is an error, never a silent default."""
    cfg, p, env = dict(DEFAULTS), config_path(), os.environ
    if p.is_file():
        data = json.loads(p.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or set(data) - set(DEFAULTS):
            raise ValueError(f"{p}: use only these settings: {', '.join(DEFAULTS)}")
        cfg.update(data)
    if env.get("SKILLAB_SESSION_QUOTA"):
        cfg["session_quota"] = float(env["SKILLAB_SESSION_QUOTA"])
    for key, var in (("scrub", "SKILLAB_PII_SCRUBBER"), ("cost", "SKILLAB_COST_SENTINEL")):
        v = env.get(var, "").strip().lower()
        if v:
            if v not in OFF + ON:
                raise ValueError(f"{var} must be on or off, not {v!r}")
            cfg[key] = v in ON
    q = cfg["session_quota"]
    if q is not None:
        if isinstance(q, bool) or not isinstance(q, (int, float)) or not math.isfinite(q) or q <= 0:
            raise ValueError("session_quota must be a number of tokens above 0")
        cfg["session_quota"] = int(q) if float(q).is_integer() else q
    if not isinstance(cfg["scrub"], bool) or not isinstance(cfg["cost"], bool) or not isinstance(cfg["names"], list) or not isinstance(cfg["prices"], dict):
        raise ValueError("scrub and cost must be true or false, names a list and prices an object")
    return cfg


# ------------------------------------------------------------------ personal data

def is_external(provider: Any) -> bool:
    """True when the prompt leaves this computer. A "local" provider pointed at another host counts as external."""
    if getattr(provider, "offline", False):
        return False
    conf = getattr(provider, "config", None) or {}
    url = str(conf.get("base_url") or conf.get("host") or "")
    if url:
        host = urlparse(url if "://" in url else "http://" + url).hostname or ""
        try:
            return not (host == "localhost" or ipaddress.ip_address(host).is_loopback)
        except ValueError:
            return True
    return not getattr(getattr(provider, "capabilities", None), "local", False)


def scrub_for_log(value: Any) -> Any:
    """For anything the Router writes to a log. Only an explicit "off" turns it off: a broken config still scrubs."""
    try:
        cfg = load_config()
    except (OSError, ValueError):
        cfg = DEFAULTS
    return Scrubber(cfg["names"], secrets=False).value(value) if cfg["scrub"] else value    # the log redacts secrets itself


# ------------------------------------------------------------------ measured tokens

def measured(usage: dict[str, Any] | None) -> dict[str, int] | None:
    """{"in", "out"} from what a provider reported (OpenAI, Anthropic, Gemini and Ollama names), or None."""
    u = usage or {}

    def pick(*names: str) -> int | None:
        return next((u[n] for n in names if isinstance(u.get(n), int) and not isinstance(u[n], bool) and u[n] >= 0), None)

    tin, tout = pick("prompt_tokens", "input_tokens", "promptTokenCount"), pick("completion_tokens", "output_tokens", "candidatesTokenCount")
    if tin is None or tout is None:
        return None
    return {"in": tin + sum(pick(n) or 0 for n in ("cache_creation_input_tokens", "cache_read_input_tokens")), "out": tout + (pick("thoughtsTokenCount") or 0)}


class Meter(threading.local):
    """The model calls of the request this thread is working on."""

    def __init__(self) -> None:
        self.start()

    def start(self, earlier: list[int | None] | None = None) -> None:
        self.earlier = list(earlier or [])      # tokens per call in this session, before this request
        self.calls: list[dict[str, int] | None] = []
        self.report: dict[str, Any] | None = None
        self.stopped = False

    def tokens(self) -> list[int | None]:
        return self.earlier + [None if c is None else c["in"] + c["out"] for c in self.calls]

    def total(self) -> dict[str, Any]:
        """The request's own use. The sums stay None when a call was not measured, because they would be too low."""
        known = [c for c in self.calls if c is not None]
        full = bool(known) and len(known) == len(self.calls)
        return {"model_calls": len(self.calls), "unmeasured_calls": len(self.calls) - len(known),
                "usage_in": sum(c["in"] for c in known) if full else None, "usage_out": sum(c["out"] for c in known) if full else None}


class WatchedProvider:
    """A provider with the three checks around complete(). Everything else is the provider's own."""

    def __init__(self, inner: Any, meter: Meter, sleeper: Any):
        self.inner, self.meter, self.sleeper = inner, meter, sleeper
        self._caller = inner

    def __getattr__(self, name: str) -> Any:
        if name in ("inner", "meter", "sleeper", "_caller"):        # not set yet, for example while being copied
            raise AttributeError(name)
        return getattr(self.inner, name)

    def through(self, caller: Any) -> WatchedProvider:
        """The same checks, with the call made by a sandbox that wraps the provider."""
        w = WatchedProvider(self.inner, self.meter, self.sleeper)
        w._caller = caller
        return w

    def complete(self, messages: list[dict], max_tokens: int = 1200, json_mode: bool = False) -> Completion:
        cfg = load_config()
        if cfg["session_quota"] is not None:
            rep = rate_limit_guardian.evaluate(self.meter.tokens(), cfg["session_quota"], cfg["warn"], cfg["max_delay_ms"])
            waited = pdelay.apply(rep["delay_ms"], self.sleeper()) if rep["verdict"] == "throttle" else 0
            self.meter.report = {**rep, "waited_ms": waited + (self.meter.report or {}).get("waited_ms", 0)}
            if rep["verdict"] == "stop":
                self.meter.stopped = True
                raise RateLimited(f"Rate-limit Guardian stopped this call: {rep['summary']}")
        scrub = Scrubber(cfg["names"]) if cfg["scrub"] and is_external(self.inner) else None
        if scrub:
            messages = [{**m, "content": scrub.value(m.get("content"))} for m in messages]
        used = None
        try:
            comp = self._caller.complete(messages, max_tokens=max_tokens, json_mode=json_mode)
            used = measured(comp.usage)
        finally:
            self.meter.calls.append(used)       # a call that failed may still have used tokens: unmeasured
        if scrub and comp.text:
            comp.text = scrub.restore(comp.text)
        return comp

    chat = complete

    def stream(self, messages: list[dict], max_tokens: int = 1200) -> Any:
        yield self.complete(messages, max_tokens=max_tokens).text       # in one piece: a placeholder could be cut in two


# ------------------------------------------------------------------ around one request

def start(router: Any, session_id: str | None) -> None:
    router.meter.start(router.sessions.get(session_id).prefs.get("tokens_per_call") if session_id else None)


def finish(router: Any, res: Any) -> None:
    """Keep the session's measured calls and attach Rate-limit Guardian's report. Runs before the audit log entry."""
    m = router.meter
    if m.calls and load_config()["session_quota"] is not None:
        sess = router.sessions.get(res.session_id)
        sess.prefs["tokens_per_call"] = m.tokens()
        router.sessions.save(sess)
    if m.report:
        res.rate_limit = m.report
        if m.report["verdict"] in ("throttle", "stop"):
            res.notes = [*res.notes, f"Rate-limit Guardian: {m.report['summary']}"]


def quota(router: Any, calls: list[Any] | None = None, session_id: str | None = None, limit: float | None = None, warn: float | None = None) -> dict[str, Any]:
    """Rate-limit Guardian on its own: the given calls, or those a session of this Router has made."""
    cfg = load_config()
    if session_id:
        if session_id not in router.sessions.list():
            raise ValueError(f"no session {session_id!r}")
        calls = router.sessions.get(session_id).prefs.get("tokens_per_call") or []
    limit = cfg["session_quota"] if limit is None else limit
    limit = int(limit) if isinstance(limit, float) and limit.is_integer() else limit
    return rate_limit_guardian.evaluate(calls or [], limit, cfg["warn"] if warn is None else warn, cfg["max_delay_ms"])


def scrub_text(text: str, names: list[str] | None = None) -> dict[str, Any]:
    return scrub(text, [*load_config()["names"], *(names or [])])


def records(directory: str | None = None, skill: str | None = None, limit: int | None = None) -> list[dict[str, Any]]:
    """Skill runs from the local audit log, in the form Cost Sentinel takes. Entries from before this was measured have no tokens."""
    from . import auditlog

    rows = auditlog.query(event="skill_execution", skill=skill, limit=limit, directory=directory)
    det = [(r, r.get("details") if isinstance(r.get("details"), dict) else {}) for r in rows]
    return [{"skill": r.get("skill"), "request": f"audit entry {r.get('seq')}", "model": d.get("model"), "tokens_in": d.get("usage_in"),
             "tokens_out": d.get("usage_out")} for r, d in det if r.get("outcome") != "blocked"]


def spend(records_: list[dict[str, Any]] | None = None, prices: dict[str, Any] | None = None, factor: float | None = None,
          min_history: int | None = None, skill: str | None = None, latest_only: bool = False) -> dict[str, Any]:
    """Cost Sentinel over the given requests, or over the local audit log, with the configured prices unless some are given."""
    cfg = load_config()
    rows = records(skill=skill, limit=HISTORY if latest_only else None) if records_ is None else [r for r in records_ if skill in (None, r.get("skill"))]
    return cost_sentinel.review(rows, cfg["prices"] if prices is None else prices, cfg["cost_factor"] if factor is None else factor,
                                cfg["cost_min_history"] if min_history is None else min_history, latest_only)


def watch_cost(res: Any, logged: bool) -> None:
    """Compare the run that was just logged with the earlier ones of the same skill. Advice only: it never stops a reply."""
    if not load_config()["cost"] or not logged:
        return
    try:
        rep = spend(skill=(res.skill or {}).get("id"), latest_only=True)
    except Exception as exc:  # noqa: BLE001
        res.cost = {"verdict": "error", "summary": f"Cost Sentinel could not run: {type(exc).__name__}."}
        return
    res.cost = rep
    if rep["verdict"] == "alert":
        res.notes = [*res.notes, f"Cost Sentinel: {rep['summary']}"]
