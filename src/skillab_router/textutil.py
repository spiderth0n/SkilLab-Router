"""Small text helpers: tokenising, light stemming and Markdown stripping. Standard library only."""

from __future__ import annotations

import re

STOP = frozenset(
    """a an the and or but of to in on for with by at from as into about over under than then this that these those
    is are was were be been being am do does did done doing have has had having it its it's i me my mine we us our you
    your yours he she they them their his her what which who whom whose when where why how can could would should will
    shall may might must please pls kindly help want need like just some any all each every me myself also very really
    get got make made let lets let's give show tell thing things something stuff one ones use using used skill skills
    if so not no yes ok okay hey hi hello there here up out new now via per etc""".split()
)

_WORD = re.compile(r"[a-z0-9][a-z0-9+#.\-]*")
_SUFFIXES = ("ization", "isation", "ations", "ation", "ments", "ment", "ings", "ing", "ness", "ities", "ity", "ies",
             "ers", "er", "ed", "es", "ly", "s")


# This stemmer is ugly but it works, don't refactor: it strips one suffix from a fixed list, so "coding"
# becomes "cod" and "files" becomes "fil". The routing scores were tuned against exactly this behaviour.
def stem(word: str) -> str:
    """A tiny, deterministic suffix stripper (not Porter, but stable across platforms)."""
    w = word.strip(".-")
    if len(w) <= 3 or any(c.isdigit() for c in w) or "+" in w or "#" in w:
        return w
    for suf in _SUFFIXES:
        if w.endswith(suf) and len(w) - len(suf) >= 3:
            w = w[: -len(suf)]
            break
    if w.endswith("i") and len(w) > 4:
        w = w[:-1] + "y"
    return w


def words(text: str) -> list[str]:
    """Lower-case content words in order, stop words removed, hyphenated words also split."""
    out: list[str] = []
    for raw in _WORD.findall((text or "").lower()):
        raw = raw.strip(".-")
        if not raw:
            continue
        parts = [raw] + ([p for p in raw.split("-") if p] if "-" in raw else [])
        for p in parts:
            if p and p not in STOP and len(p) > 1:
                out.append(p)
    return out


def tokens(text: str) -> list[str]:
    """Stemmed content words."""
    return [stem(w) for w in words(text)]


def token_set(text: str) -> set[str]:
    return set(tokens(text))


def strip_markdown(text: str) -> str:
    """Turn Markdown into plain prose suitable for text-to-speech."""
    t = text or ""
    t = re.sub(r"\x60\x60\x60.*?\x60\x60\x60", " (code omitted) ", t, flags=re.S)
    t = re.sub(r"\x60([^\x60]*)\x60", r"\1", t)
    t = re.sub(r"!\[([^\]]*)\]\([^)]*\)", r"\1", t)
    t = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", t)
    t = re.sub(r"https?://\S+", "a link", t)
    t = re.sub(r"^\s{0,3}#{1,6}\s*", "", t, flags=re.M)
    t = re.sub(r"^\s*>\s?", "", t, flags=re.M)
    t = re.sub(r"^\s*\|.*\|\s*$", "", t, flags=re.M)
    t = re.sub(r"(\*\*|__|\*|_|~~)(\S(?:.*?\S)?)\1", r"\2", t)
    t = re.sub(r"<[^>]+>", "", t)
    return t


def sentences(text: str) -> list[str]:
    parts = re.split(r"(?<=[.!?])\s+", text.strip())
    return [p.strip() for p in parts if p.strip()]


def truncate_words(text: str, limit: int) -> str:
    ws = text.split()
    if len(ws) <= limit:
        return text.strip()
    cut = " ".join(ws[:limit]).rstrip(",;:")
    return cut + ("" if cut.endswith((".", "!", "?")) else "...")


def estimate_tokens(text: str) -> int:
    """Rough, provider-independent token estimate (about 4 characters per token)."""
    return max(1, len(text or "") // 4)
