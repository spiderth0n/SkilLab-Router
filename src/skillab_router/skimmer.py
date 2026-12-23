"""Skimmer: skim a prompt down to the user's own keywords (standard library only, every OS).

Lossless on the user's content keywords: only known filler words and phrases (pleasantries, hedges,
polite openers) and exact repeats of an earlier phrase are removed. Every kept word is the user's own,
in the user's order, with its original spelling. Quoted text, code (backticks or fenced blocks),
identifiers, numbers and non-English words are always kept. Words that match the user's personal
keyword patterns (from a style-twin profile) are always kept. Deterministic: no sampling, fixed rules.

    python skimmer.py skim "Hi, could you please review my Python function for bugs? Thanks!"
    python skimmer.py skim "..." --profile profile.json --json
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import unicodedata
from pathlib import Path
from typing import Any

FILLER_PHRASES = [
    "i was wondering if you could", "i was wondering if you can", "i was wondering if", "i would like you to",
    "i'd like you to", "i want you to", "i need you to", "would you be so kind as to", "would you mind",
    "could you please", "can you please", "would you please", "could you kindly", "can you kindly",
    "could you", "can you", "would you", "will you", "thank you very much", "thanks in advance", "thank you",
    "thanks a lot", "good morning", "good afternoon", "good evening", "if you please", "if possible",
    "please kindly",
]
FILLER_WORDS = {"hi", "hello", "hey", "hiya", "please", "kindly", "thanks", "thank", "pls", "plz", "thx"}
EDGE_FILLER = {"so", "well", "okay", "ok", "um", "uh", "basically"}
STOP_KEYWORDS = {"a", "an", "the", "my", "me", "i", "to", "of", "for", "in", "on", "and", "or", "is", "it", "this",
                 "that", "with", "be", "as", "at", "by", "from"}

TOKEN_RE = re.compile(r"\s+|[^\s]+", re.UNICODE)
PROTECT_RE = re.compile(r"```.*?(?:```|$)|~~~.*?(?:~~~|$)|`[^`\n]*`|\"[^\"\n]*\"|\u201c[^\u201d\n]*\u201d", re.S)


def config_path() -> Path:
    env = os.environ.get("SKILLAB_SKIMMER_CONFIG")
    return Path(env).expanduser() if env else Path.home() / ".skillab" / "skimmer.json"


def load_config() -> dict[str, Any]:
    """Skimmer config: opt-in (off by default), from the config file, then SKILLAB_SKIMMER=on|off."""
    cfg: dict[str, Any] = {"enabled": False, "drop_repeats": True, "personal_keywords": []}
    try:
        data = json.loads(config_path().read_text(encoding="utf-8"))
        if isinstance(data, dict):
            cfg.update({k: v for k, v in data.items() if k in cfg})
    except (OSError, ValueError):
        pass
    env = os.environ.get("SKILLAB_SKIMMER", "").strip().lower()
    if env in ("1", "on", "true", "yes"):
        cfg["enabled"] = True
    elif env in ("0", "off", "false", "no"):
        cfg["enabled"] = False
    return cfg


def _norm(word: str) -> str:
    return unicodedata.normalize("NFC", word).lower().replace("\u2019", "'")


def _is_word_char(c: str) -> bool:
    return c == "_" or unicodedata.category(c)[0] in "LNM"


def personal_patterns(profile: Any) -> list[str]:
    """Personal keyword patterns from a style-twin profile (modulator output or bare style_profile)."""
    if not isinstance(profile, dict):
        return []
    found: list[Any] = []
    for holder in (profile, profile.get("style_profile"), profile.get("proficiency_vector")):
        if isinstance(holder, dict):
            for key in ("personal_keywords", "keyword_patterns", "personal_keyword_patterns"):
                v = holder.get(key)
                if isinstance(v, list):
                    found += v
                elif isinstance(v, dict) and isinstance(v.get("patterns"), list):
                    found += v["patterns"]
    out: list[str] = []
    for p in found:
        if isinstance(p, dict):
            p = p.get("pattern") or p.get("keyword")
        if isinstance(p, str) and p.strip() and _norm(p.strip()) not in out:
            out.append(_norm(p.strip()))
    return out


def _protected_spans(text: str) -> list[tuple[int, int]]:
    return [(m.start(), m.end()) for m in PROTECT_RE.finditer(text)]


def tokenize(text: str) -> list[dict[str, Any]]:
    """Split into word chunks (a word plus the punctuation glued to it)."""
    spans = _protected_spans(text)
    raw_chunks: list[dict[str, Any]] = []
    for m in TOKEN_RE.finditer(text):
        raw = m.group(0)
        if raw.isspace():
            raw_chunks.append({"kind": "space", "text": raw})
            continue
        prot = any(a <= m.start() < b for a, b in spans)
        if prot:
            raw_chunks.append({"kind": "word", "text": raw, "core": raw, "prefix": "", "suffix": "", "protected": True,
                               "drop": False})
            continue
        i, j = 0, len(raw)
        while i < j and not _is_word_char(raw[i]):
            i += 1
        while j > i and not _is_word_char(raw[j - 1]):
            j -= 1
        if i == j:
            raw_chunks.append({"kind": "punct", "text": raw})
            continue
        raw_chunks.append({"kind": "word", "text": raw, "prefix": raw[:i], "core": raw[i:j], "suffix": raw[j:],
                           "protected": False, "drop": False})
    out: list[dict[str, Any]] = []
    pending_prefix = ""
    for k, c in enumerate(raw_chunks):
        if c["kind"] == "punct":
            prev_nospace = k > 0 and raw_chunks[k - 1]["kind"] != "space" and out and out[-1] is raw_chunks[k - 1]
            if prev_nospace:
                out[-1]["suffix"] += c["text"]
                out[-1]["text"] += c["text"]
            elif k + 1 < len(raw_chunks) and raw_chunks[k + 1]["kind"] == "word":
                pending_prefix += c["text"]
            elif out:
                out[-1]["suffix"] += " " + c["text"]
                out[-1]["text"] += " " + c["text"]
            else:
                pending_prefix += c["text"]
        elif c["kind"] == "word":
            if pending_prefix:
                c["prefix"] = pending_prefix + c["prefix"]
                c["text"] = pending_prefix + c["text"]
                pending_prefix = ""
            out.append(c)
    return out


def _guard_personal(words: list[dict[str, Any]], patterns: list[str]) -> None:
    single = {p for p in patterns if " " not in p}
    multi = sorted((p.split() for p in patterns if " " in p), key=len, reverse=True)
    norms = [_norm(w["core"]) for w in words]
    for w, n in zip(words, norms, strict=True):
        if n in single:
            w["personal"] = True
    for ph in multi:
        for pos in range(0, len(words) - len(ph) + 1):
            if norms[pos:pos + len(ph)] == ph:
                for w in words[pos:pos + len(ph)]:
                    w["personal"] = True


def _guarded(w: dict[str, Any]) -> bool:
    return bool(w["protected"] or w.get("personal"))


def skim(text: str, profile: Any = None, personal: list[str] | None = None, drop_repeats: bool = True) -> dict[str, Any]:
    """Return {"original", "skimmed", "keywords", "removed", "personal_kept"}."""
    text = text or ""
    patterns = list(dict.fromkeys([_norm(p) for p in (personal or []) if p.strip()] + personal_patterns(profile)))
    words = tokenize(text)
    _guard_personal(words, patterns)
    norms = [_norm(w["core"]) for w in words]

    # 1. multi-word filler phrases, longest first
    phrases = sorted((p.split() for p in FILLER_PHRASES), key=len, reverse=True)
    pos = 0
    while pos < len(words):
        hit = 0
        for ph in phrases:
            n = len(ph)
            if norms[pos:pos + n] == ph and not any(_guarded(w) for w in words[pos:pos + n]):
                hit = n
                break
        if hit:
            for w in words[pos:pos + hit]:
                w["drop"] = True
            pos += hit
        else:
            pos += 1

    # 2. single filler words; edge fillers only at the start or end of what remains
    alive_before = 0
    for n, w in enumerate(words):
        if w["drop"]:
            continue
        if _guarded(w):
            alive_before += 1
            continue
        if norms[n] in FILLER_WORDS:
            w["drop"] = True
        elif norms[n] in EDGE_FILLER and (alive_before == 0 or all(x["drop"] for x in words[n + 1:])):
            w["drop"] = True
        else:
            alive_before += 1

    # 3. exact repeats: a run of >= 3 words that already appeared earlier is the user repeating themselves
    if drop_repeats:
        kept_idx = [n for n, w in enumerate(words) if not w["drop"]]
        seq = [norms[n] for n in kept_idx]
        j = 0
        while j < len(seq):
            best = 0
            for start in range(0, j):
                L = 0
                while j + L < len(seq) and start + L < j and seq[start + L] == seq[j + L]:
                    L += 1
                best = max(best, L)
            if best >= 3:
                for k in range(j, j + best):
                    if not _guarded(words[kept_idx[k]]):
                        words[kept_idx[k]]["drop"] = True
                j += best
            else:
                j += 1

    kept = [w for w in words if not w["drop"]]
    pieces = []
    for idx, w in enumerate(kept):
        piece = w["text"]
        if idx == 0 and words and words[0]["drop"]:
            piece = re.sub(r"^[,;:]+\s*", "", piece)
        pieces.append(piece)
    skimmed = " ".join(p for p in pieces if p)
    if kept and words[-1]["drop"]:
        # the final punctuation belonged to removed trailing filler ("...? Thanks!") -> keep the sentence end
        tail = words[-1].get("suffix", "")
        end = "".join(ch for ch in tail if ch in "?!.)")
        if end and not skimmed.endswith(tuple("?!.\u2026")):
            skimmed += end[-1]
        elif end and skimmed.endswith(tuple("?!.\u2026")) and end[-1] in ")":
            skimmed += end[-1]
    skimmed = skimmed.strip()
    if not skimmed and text.strip():
        # everything looked like filler: never return an empty prompt, keep the user's words unchanged
        skimmed = text.strip()
        kept = list(words)
        for w in words:
            w["drop"] = False

    keywords: list[str] = []
    seen: set[str] = set()
    for w in kept:
        core = w["core"]
        if _norm(core) not in seen and _norm(core) not in STOP_KEYWORDS:
            seen.add(_norm(core))
            keywords.append(core)
    return {"original": text, "skimmed": skimmed, "keywords": keywords,
            "removed": [w["core"] for w in words if w["drop"]],
            "personal_kept": [w["core"] for w in kept if w.get("personal")]}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Skimmer: skim a prompt down to the user's own keywords.")
    ap.add_argument("action", nargs="?", default="skim", choices=["skim", "config"])
    ap.add_argument("text", nargs="*", help="The prompt to skim (or read from stdin)")
    ap.add_argument("--profile", help="Style-twin profile JSON with personal keyword patterns")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    if a.action == "config":
        print(json.dumps({**load_config(), "config_path": str(config_path())}, indent=2))
        return 0
    text = " ".join(a.text) if a.text else sys.stdin.read()
    profile = json.loads(Path(a.profile).expanduser().read_text(encoding="utf-8")) if a.profile else None
    res = skim(text, profile)
    if a.json:
        print(json.dumps(res, indent=2, ensure_ascii=False))
    else:
        print(res["skimmed"])
        print("Kept keywords: " + ", ".join(res["keywords"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
