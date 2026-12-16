"""Speech-ready text for Friday's text-to-speech: no Markdown, no URLs, short, lists of at most three items."""

from __future__ import annotations

import re

from .textutil import sentences, strip_markdown, truncate_words

_EMOJI = re.compile("[\U0001F300-\U0001FAFF\U00002600-\U000027BF\U0001F000-\U0001F2FF]")
_BULLET = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+(.*)$")


def _join_items(items: list[str]) -> str:
    items = [i.rstrip(".;: ") for i in items if i.strip()]
    if not items:
        return ""
    if len(items) == 1:
        return items[0]
    return ", ".join(items[:-1]) + " and " + items[-1]


def to_speech(text: str, max_words: int = 40, max_list: int = 3) -> str:
    """Convert Markdown or prose into one short paragraph that reads well aloud."""
    plain = strip_markdown(text or "")
    plain = _EMOJI.sub("", plain)
    lines, chunks, bullets = plain.splitlines(), [], []
    for ln in lines + [""]:
        m = _BULLET.match(ln)
        if m:
            bullets.append(m.group(1).strip())
            continue
        if bullets:
            more = len(bullets) - max_list
            chunk = _join_items(bullets[:max_list])
            chunks.append(chunk + (f", plus {more} more" if more > 0 else "") + ".")
            bullets = []
        if ln.strip():
            chunks.append(ln.strip())
    out = " ".join(chunks)
    out = re.sub(r"\s+", " ", out).strip()
    out = re.sub(r"\s+([,.!?;:])", r"\1", out)
    out = re.sub(r"\.{2,}(?!\.)", ".", out) if not out.endswith("...") else out
    return truncate_words(out, max_words)


def first_sentences(text: str, n: int = 2) -> str:
    return " ".join(sentences(strip_markdown(text))[:n])


def short_option(option: str, words: int = 9) -> str:
    o = re.sub(r"\s*\([^)]*\)", "", option).strip().rstrip(".")
    return truncate_words(o, words).rstrip(".")


def speak_options(options: list[str], n: int = 2) -> str:
    picks = [short_option(o) for o in options[:n] if o.strip()]
    if not picks:
        return ""
    picks = [p[0].lower() + p[1:] if p[:1].isupper() and not p[1:2].isupper() else p for p in picks]
    return "You can say: " + " or ".join(picks) + "."
