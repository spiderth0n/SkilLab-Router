"""The hook for the Language Engine (SkilLab-Lingo): before routing, before the skill runs and after the finished result.

There is no language logic here. SkilLab-Lingo trims the request in the user's own language and says which catalogue words it
is about; this module hands those to the router. Without the engine, or for a language it does not support, Polyglot does the work.
"""
from __future__ import annotations

import os
from typing import Any

from . import hallucination_fix, polyglotting, skimmer

ON = ("1", "on", "true", "yes")


def engine() -> Any | None:
    try:
        import skillab_lingo
        from skillab_lingo import interview
    except ImportError:
        return None
    hallucination_fix.NATIVE = interview.denies     # "no" and "my brother" in other languages
    return skillab_lingo


def wanted(router: Any, on: bool | None, opts: dict[str, Any]) -> bool:
    """The per-request choice, then the Router's setting, then SKILLAB_LANGUAGE_ENGINE and the config file. Asking for Polyglot by name wins."""
    if on is not None:
        return bool(on)
    if opts.get("polyglot") or opts.get("polyglot_chain"):
        return False
    if router.config.language_engine is not None:
        return bool(router.config.language_engine)
    lingo = engine()
    return bool(lingo.load_config()["enabled"]) if lingo else os.environ.get("SKILLAB_LANGUAGE_ENGINE", "").strip().lower() in ON


def check_language(value: str | None) -> None:
    """Raise ValueError for a language nobody knows. Hinglish is only known to the engine."""
    from .polyglot import language_code

    lingo = engine()
    (lingo.language_code if lingo else language_code)(value)


def begin(router: Any, request: str, session_id: str | None, on: bool | None, opts: dict[str, Any]) -> dict[str, Any]:
    """{"request", "polyglot": options for Polyglot, "state": None or what the later steps need}."""
    memo = (router.sessions.get(session_id).prefs.get("language_engine") or {}) if session_id else {}
    if on is None and memo.get("opts") and all(v is None for v in opts.values()):
        on, opts = memo["opts"]     # a per-request choice also covers the answer to a pending question
    out: dict[str, Any] = {"request": request, "polyglot": opts, "state": None}
    if not (request or "").strip() or not wanted(router, on, opts):
        return out
    lingo, fallback = engine(), {**opts, "polyglot": opts.get("polyglot") is not False}
    if lingo is None:
        return {**out, "polyglot": fallback}
    state = {"code": memo.get("code"), "query": None, "prep": None, "opts": (on, opts)}
    ours = {**out, "polyglot": {**opts, "polyglot": False, "language": None}, "state": state}
    picked = (memo.get("options") or {}).get(request.strip())
    if picked:      # the user sent back one of the translated options
        return {**ours, "request": picked}
    cfg = skimmer.load_config()
    prep = lingo.understand(request, opts.get("language") or lingo.load_config()["language"], router._style_profile(),
                            personal=list(cfg.get("personal_keywords") or []), drop_repeats=bool(cfg.get("drop_repeats", True)))
    code = prep["language"]["code"]
    if memo.get("code") and (code is None or prep["language"]["method"] == "default"):
        return ours     # "2" or a short word: stay in the conversation's language
    if not prep["ok"]:
        # Record unsupported language safely (MalSkill + PII-scrubbed + 200-char cap) for Lingo's auto pack builder.
        if hasattr(lingo, "record_encounter"):
            try:
                lingo.record_encounter(request)
            except Exception:  # noqa: BLE001 - encounter tracking never blocks routing
                pass
        note = {"unsupported": prep["note"]} if prep.get("unsupported") else None
        return {**out, "polyglot": fallback, "state": note}
    if code in (None, "en"):
        return out
    state.update(code=code, query=lingo.search_words(prep), prep=prep)
    return {**ours, "request": prep["trimmed"]}


CHAIN_BY_DEFAULT = ("ta",)      # Tamil passed the Quality Gate chained and not alone, so Tamil goes through Skimmer and P-Delay unless told not to


def default_chain(lang: dict[str, Any] | None, chain: bool | None) -> bool | None:
    """Tamil takes the chain path (Language Engine, then Skimmer, then P-Delay) as its main path."""
    if chain is None and lang and lang.get("code") in CHAIN_BY_DEFAULT:
        return True
    return chain


def for_graph(state: dict[str, Any] | None) -> dict[str, Any] | None:
    return {"code": state["code"], "query": state["query"]} if state and "code" in state else None


def pack(lang: dict[str, Any] | None) -> dict[str, Any] | None:
    """Skimmer's word lists for this language, so the chain trims native text too."""
    lingo = engine() if lang else None
    return lingo.pack(lang["code"]) if lingo else None


def answer_note(lang: dict[str, Any] | None) -> str:
    lingo = engine() if lang else None
    if not lingo:
        return ""
    name = lingo.language_name(lang["code"]) + (" (Hindi in Latin letters, mixed with English)" if lang["code"] == "hi-Latn" else "")
    return (f"\n\nThe user writes in {name}. Work in {name}: write summary, response, assumptions and next_options in {name}. "
            "Keep the JSON keys, code, names and numbers as they are.")


def finish(router: Any, res: Any, state: dict[str, Any] | None) -> None:
    """Add what the engine did. Text the skill did not write (router messages, a skill's fixed options) is still English: Polyglot translates only that."""
    sess = router.sessions.get(res.session_id)
    if state is not None and set(state) == {"unsupported"}:
        res.display = state["unsupported"] + "\n\n" + res.display
        res.language_engine = {"supported": False, "note": state["unsupported"], "fallback": "polyglot"}
        return
    if state is None:
        if "language_engine" in sess.prefs:
            del sess.prefs["language_engine"]
            router.sessions.save(sess)
        return
    lingo, code, prep = engine(), state["code"], state["prep"]
    options: dict[str, str] = {}
    left: list[str] = []
    if code != "hi-Latn" and not getattr(router.provider, "offline", False):       # Polyglot has no Hinglish
        options, left = polyglotting.localize(router, res, code, keep=lambda t: lingo.in_language(t, code))
    if prep:
        res.request = prep["original"]
        if lingo.load_config()["show_confirmation"]:
            res.display = prep["confirmation"] + "\n\n" + res.display
    res.language_engine = {
        "language": {"code": code, "name": lingo.language_name(code)}, "original": res.request, "trimmed": prep["trimmed"] if prep else res.request,
        "removed": prep["removed"] if prep else [], "keywords": [k["text"] for k in prep["keywords"]] if prep else [],
        "lookup": prep["lookup"] if prep else [], "confirmation": prep["confirmation"] if prep else "", "untranslated": left,
        "order": ["language_engine", *((res.pacing or {}).get("order") or [])],
    }
    sess.prefs["language_engine"] = {"code": code, "options": options, "opts": state["opts"] if res.status == "needs_input" else None}
    router.sessions.save(sess)


def pack_status(lang: str | None = None) -> dict[str, Any]:
    """Inspect Lingo's auto language-pack builder status from Router or Ved."""
    lingo = engine()
    if lingo is None or not hasattr(lingo, "pack_status"):
        return {"available": False, "note": "SkilLab-Lingo pack builder is not installed"}
    return {"available": True, **lingo.pack_status(lang)}
