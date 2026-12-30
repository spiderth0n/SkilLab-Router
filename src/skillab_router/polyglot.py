"""Polyglot: use an English-only pipeline in the user's own language (standard library only, every OS).

It detects the language of a request with fixed rules (Unicode ranges for non-Latin scripts, common words and
accents for Latin-script languages), turns the request into one short standardized English prompt, and gives a
confirmation line in the user's language. The translation itself is done by whatever model you plug in: pass a
translate(text, source, target) function, or translate the text yourself and pass the English with --english.

    python polyglot.py detect "¿Puedes revisar mi función de Python?"
    python polyglot.py prepare "¿Puedes revisar mi función de Python?" --english "Can you review my Python function?"
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import unicodedata
from collections.abc import Callable
from pathlib import Path
from typing import Any

# code: (English name, script, confirmation line in that language)
LANGUAGES: dict[str, tuple[str, str, str]] = {
    "en": ("English", "Latin", "This is what I'm going to use:"),
    "hi": ("Hindi", "Devanagari", "यह प्रॉम्प्ट इस्तेमाल किया जाएगा:"),
    "es": ("Spanish", "Latin", "Esto es lo que voy a usar:"),
    "fr": ("French", "Latin", "Voici ce que je vais utiliser :"),
    "de": ("German", "Latin", "Das werde ich verwenden:"),
    "pt": ("Portuguese", "Latin", "Isto é o que vou usar:"),
    "it": ("Italian", "Latin", "Ecco cosa userò:"),
    "nl": ("Dutch", "Latin", "Dit ga ik gebruiken:"),
    "tr": ("Turkish", "Latin", "Bunu kullanacağım:"),
    "id": ("Indonesian", "Latin", "Ini yang akan saya gunakan:"),
    "vi": ("Vietnamese", "Latin", "Đây là nội dung tôi sẽ dùng:"),
    "pl": ("Polish", "Latin", "Oto czego użyję:"),
    "zh": ("Chinese", "Han", "我将使用以下内容："),
    "ja": ("Japanese", "Kana", "次の内容を使用します："),
    "ko": ("Korean", "Hangul", "다음 내용을 사용하겠습니다:"),
    "ar": ("Arabic", "Arabic", "هذا ما سأستخدمه:"),
    "fa": ("Persian", "Arabic", "از این متن استفاده می‌کنم:"),
    "ur": ("Urdu", "Arabic", "یہ استعمال کیا جائے گا:"),
    "ru": ("Russian", "Cyrillic", "Вот что я буду использовать:"),
    "uk": ("Ukrainian", "Cyrillic", "Ось що я використаю:"),
    "bn": ("Bengali", "Bengali", "আমি এটি ব্যবহার করব:"),
    "ta": ("Tamil", "Tamil", "நான் இதைப் பயன்படுத்துவேன்:"),
    "te": ("Telugu", "Telugu", "నేను దీన్ని ఉపయోగిస్తాను:"),
    "mr": ("Marathi", "Devanagari", "हे वापरले जाईल:"),
    "gu": ("Gujarati", "Gujarati", "હું આનો ઉપયોગ કરીશ:"),
    "pa": ("Punjabi", "Gurmukhi", "ਇਹ ਵਰਤਿਆ ਜਾਵੇਗਾ:"),
    "kn": ("Kannada", "Kannada", "ನಾನು ಇದನ್ನು ಬಳಸುತ್ತೇನೆ:"),
    "ml": ("Malayalam", "Malayalam", "ഞാൻ ഇത് ഉപയോഗിക്കും:"),
    "th": ("Thai", "Thai", "จะใช้ข้อความนี้:"),
    "he": ("Hebrew", "Hebrew", "אשתמש בזה:"),
    "el": ("Greek", "Greek", "Αυτό θα χρησιμοποιήσω:"),
}

RANGES: list[tuple[str, int, int]] = [
    ("Kana", 0x3040, 0x30FF), ("Han", 0x3400, 0x4DBF), ("Han", 0x4E00, 0x9FFF), ("Hangul", 0x1100, 0x11FF),
    ("Hangul", 0xAC00, 0xD7AF), ("Devanagari", 0x0900, 0x097F), ("Bengali", 0x0980, 0x09FF),
    ("Gurmukhi", 0x0A00, 0x0A7F), ("Gujarati", 0x0A80, 0x0AFF), ("Tamil", 0x0B80, 0x0BFF), ("Telugu", 0x0C00, 0x0C7F),
    ("Kannada", 0x0C80, 0x0CFF), ("Malayalam", 0x0D00, 0x0D7F), ("Thai", 0x0E00, 0x0E7F), ("Hebrew", 0x0590, 0x05FF),
    ("Arabic", 0x0600, 0x06FF), ("Arabic", 0x0750, 0x077F), ("Greek", 0x0370, 0x03FF), ("Cyrillic", 0x0400, 0x04FF),
]
SCRIPT_DEFAULT = {"Han": "zh", "Kana": "ja", "Hangul": "ko", "Devanagari": "hi", "Bengali": "bn", "Gurmukhi": "pa",
                  "Gujarati": "gu", "Tamil": "ta", "Telugu": "te", "Kannada": "kn", "Malayalam": "ml", "Thai": "th",
                  "Hebrew": "he", "Arabic": "ar", "Greek": "el", "Cyrillic": "ru"}
CJK = {"Han", "Kana", "Hangul", "Thai"}

# Common words per Latin-script language. A word listed for several languages counts less for each.
COMMON = {
    "en": "the a an is are was to of and in for on with my me you your this that it i can could would please what how why "
          "write help make do does from be have has not hello hi thanks about need want",
    "es": "el la los las un una unos de del que y en por para con mi mis me tu su es son está estoy como cómo qué cuál cuando no "
          "puedes podrías quiero necesito hola gracias favor este esta escribe escribir ayuda ayúdame hacer sobre código correo",
    "fr": "le la les un une des du de que et en pour avec mon ma mes me moi je tu vous est sont ce cette comment quoi quel quelle "
          "pourquoi peux pouvez pourriez veux voudrais bonjour merci plaît écris écrire aide aidez faire sur dans pas au aux d l s j",
    "de": "der die das ein eine einen einem den dem des und in für mit mein meine meinen mir mich ich du sie ist sind wie was warum "
          "kannst können könnten könntest bitte hallo danke schreibe schreiben hilf machen über nicht auf zu von im wir es",
    "pt": "o os as um uma de do da dos das que e em no na para com meu minha meus me você é são está como qual quando não por pode "
          "poderia quero preciso olá obrigado obrigada favor este esta escreva escrever ajuda ajude fazer sobre código",
    "it": "il lo gli la le un una uno di del della che e in per con mio mia miei mi tu è sono come cosa quale perché non puoi potresti "
          "voglio vorrei ho bisogno ciao grazie favore questo questa scrivi scrivere aiuto aiutami fare su codice al nel",
    "nl": "de het een van en in voor met mijn mij me ik je jij u is zijn hoe wat waarom kun kunt kan zou alsjeblieft hallo dank bedankt "
          "schrijf schrijven help maken over niet op te dit deze naar wil",
    "tr": "bir ve bu şu için ile benim bana ben sen nasıl ne neden mi mı mu mü lütfen merhaba teşekkürler teşekkür ederim yaz yazmak "
          "yardım eder misin istiyorum hakkında değil var yok kontrol et ederek",
    "id": "yang dan di ke dari untuk dengan saya aku kamu anda ini itu adalah bagaimana apa mengapa kenapa bisa bisakah tolong halo terima "
          "kasih tulis tuliskan menulis bantu membuat tentang tidak sebuah mohon akan",
    "vi": "tôi bạn của và là một cho với này đó làm thế nào gì tại sao có thể giúp vui lòng xin chào cảm ơn viết không được về các những hãy",
    "pl": "i w na z do dla o jest są to ten ta mój moja moje mi mnie ja ty jak co dlaczego czy możesz proszę cześć dzień dobry dziękuję "
          "napisz napisać pomóż zrobić nie się od po",
}
ACCENTS = {"es": "ñ¿¡", "fr": "çœêèùûîëï", "de": "ßäöü", "pt": "ãõç", "it": "òìù", "tr": "ğışİ", "pl": "ąęłńśźż",
           "vi": "ăđơưạảấầẩẫậắằẳẵặẹẻẽếềểễệỉịọỏốồổỗộớờởỡợụủứừửữựỳỵỷỹ"}
_WORDS = {k: frozenset(v.split()) for k, v in COMMON.items()}
_DF: dict[str, int] = {}
for _ws in _WORDS.values():
    for _w in _ws:
        _DF[_w] = _DF.get(_w, 0) + 1

CODE_RE = re.compile(r"```.*?(?:```|$)|~~~.*?(?:~~~|$)|`[^`\n]*`", re.S)
LINK_RE = re.compile(r"https?://[^\s<>\"')\]，。、！？]+|[\w.+-]+@[\w-]+\.[A-Za-z.]{2,}")
QUOTE_RE = re.compile(r"\"[^\"\n]*\"|\u201c[^\u201d\n]*\u201d|\u00ab[^\u00bb\n]*\u00bb|\u300c[^\u300d\n]*\u300d|(?<!\w)'[^'\n]*'(?!\w)")
TERM_RE = re.compile(r"(?<![A-Za-z0-9_])[A-Za-z][A-Za-z0-9_+#./-]*[A-Za-z0-9_+#]|(?<![A-Za-z0-9_])[A-Z](?![A-Za-z0-9_])")
TERM_EDGE = ".,;:!?/-"

Translate = Callable[[str, str, str], str]


def config_path() -> Path:
    env = os.environ.get("SKILLAB_POLYGLOT_CONFIG")
    return Path(env).expanduser() if env else Path.home() / ".skillab" / "polyglot.json"


def load_config() -> dict[str, Any]:
    """Polyglot config: opt-in (off by default), from the config file, then SKILLAB_POLYGLOT=on|off."""
    cfg: dict[str, Any] = {"enabled": False, "language": "auto", "show_confirmation": True}
    try:
        data = json.loads(config_path().read_text(encoding="utf-8"))
        if isinstance(data, dict):
            cfg.update({k: v for k, v in data.items() if k in cfg})
    except (OSError, ValueError):
        pass
    env = os.environ.get("SKILLAB_POLYGLOT", "").strip().lower()
    if env in ("1", "on", "true", "yes"):
        cfg["enabled"] = True
    elif env in ("0", "off", "false", "no"):
        cfg["enabled"] = False
    return cfg


def language_code(value: str | None) -> str | None:
    """"hi", "hi-IN" or "Hindi" -> "hi"; None or "auto" -> None. An unknown language raises ValueError."""
    v = (value or "").strip().lower()
    if v in ("", "auto"):
        return None
    base = re.split(r"[-_]", v)[0]
    if base in LANGUAGES:
        return base
    for code, (name, _, _) in LANGUAGES.items():
        if name.lower() == v:
            return code
    raise ValueError(f"unknown language {value!r}; use one of: " + ", ".join(sorted(LANGUAGES)))


def language_name(code: str) -> str:
    return LANGUAGES[code][0]


def script_of(ch: str) -> str | None:
    if not ch.isalpha() and unicodedata.category(ch)[0] != "M":
        return None
    o = ord(ch)
    if o < 0x0250 or 0x1E00 <= o <= 0x1EFF:
        return "Latin" if ch.isalpha() else None
    for name, a, b in RANGES:
        if a <= o <= b:
            return name
    return None


def _strip(text: str) -> str:
    """The user's own prose: no code, links or quoted text (unless nothing else is left)."""
    bare = LINK_RE.sub(" ", CODE_RE.sub(" ", text))
    prose = QUOTE_RE.sub(" ", bare)
    return prose if any(c.isalpha() for c in prose) else bare


def _latin_scores(text: str) -> tuple[dict[str, float], dict[str, int]]:
    words = re.findall(r"[^\W\d_]+", text)
    scores = dict.fromkeys(_WORDS, 0.0)
    hits = dict.fromkeys(_WORDS, 0)
    for w in words:
        for lang, ws in _WORDS.items():
            if w in ws:
                scores[lang] += 1.0 / _DF[w]
                hits[lang] += 1
    for lang, chars in ACCENTS.items():
        n = sum(text.count(c) for c in chars)
        scores[lang] += min(3, n) * 0.7
    return scores, hits


def detect(text: str) -> dict[str, Any]:
    """{"code", "name", "script", "confidence", "method"}. code is None when the text has no letters (e.g. "2")."""
    prose = unicodedata.normalize("NFC", _strip(text or ""))
    counts: dict[str, int] = {}
    units: dict[str, float] = {}
    latin_words = len(re.findall(r"[A-Za-z\u00c0-\u024f\u1e00-\u1eff]+", prose))
    prev = None
    for ch in prose:
        s = script_of(ch)
        if s and s != "Latin":
            counts[s] = counts.get(s, 0) + 1
            if s in CJK:
                units[s] = units.get(s, 0) + 0.5
            elif s != prev:
                units[s] = units.get(s, 0) + 1
        prev = s
    if not counts and not latin_words:
        return {"code": None, "name": None, "script": None, "confidence": 0.0, "method": "no-letters"}
    low = prose.lower()
    scores, hits = _latin_scores(low)
    if counts:
        total = sum(units.values())
        mostly_latin = latin_words > total and max(hits.values()) >= 2
        if not mostly_latin:
            code, script = _by_script(prose, counts)
            return {"code": code, "name": language_name(code), "script": script,
                    "confidence": round(min(1.0, 0.7 + 0.3 * total / (total + latin_words)), 2), "method": "script"}
    ranked = sorted(scores.items(), key=lambda kv: -kv[1])
    (best, s1), (_, s2) = ranked[0], ranked[1]
    if s1 < 0.3 or (s1 == s2 and scores["en"] == s1):
        return {"code": "en", "name": "English", "script": "Latin", "confidence": 0.3, "method": "default"}
    return {"code": best, "name": language_name(best), "script": "Latin",
            "confidence": round(min(0.99, 0.5 + 0.5 * (s1 - s2) / s1), 2), "method": "words"}


def _by_script(text: str, counts: dict[str, int]) -> tuple[str, str]:
    if re.search("[\u3040-\u309f]", text) or counts.get("Kana", 0) >= 2 or (counts.get("Kana") and not counts.get("Han")):
        return "ja", "Kana"
    script = max(counts, key=lambda k: counts[k])
    if script == "Kana":  # a single katakana sign inside Chinese text
        script = "Han"
    code = SCRIPT_DEFAULT[script]
    words = set(re.findall(r"[\w\u0900-\u097f]+", text))
    if script == "Devanagari" and ("ळ" in text or words & {"आहे", "आहेत", "मला", "आणि", "नाही", "काय", "माझा", "माझी", "माझे", "करा", "साठी", "तुम्ही"}):
        code = "mr"
    elif script == "Arabic":
        if re.search("[ٹڈڑںےھہ]", text):
            code = "ur"
        elif re.search("[پچژگکی]", text):
            code = "fa"
    elif script == "Cyrillic" and re.search("[іїєґІЇЄҐ]", text):
        code = "uk"
    return code, script


def must_keep(text: str, script: str | None = None) -> list[str]:
    """Parts a translation must carry over as written: inline code, links, numbers and, for non-Latin text, Latin-script terms."""
    keep = [m.group(0) for m in CODE_RE.finditer(text)]
    rest = CODE_RE.sub(" ", text)
    keep += [m.group(0).rstrip(".,;:!?") for m in LINK_RE.finditer(rest)]
    rest = LINK_RE.sub(" ", rest)
    keep += re.findall(r"\d+(?:[.,:/-]\d+)*", ascii_digits(rest))
    if script not in (None, "Latin"):
        keep += [t for t in (m.group(0).strip(TERM_EDGE) for m in TERM_RE.finditer(rest)) if t]
    return list(dict.fromkeys(keep))


def ascii_digits(text: str) -> str:
    return "".join(str(unicodedata.digit(c)) if c.isdigit() and not c.isascii() and unicodedata.category(c) == "Nd" else c for c in text)


def tidy(text: str) -> str:
    """Remove wrappers small models add around a translation."""
    t = (text or "").strip()
    t = re.sub(r"^<text>\s*|\s*</text>$", "", t).strip()
    t = re.sub(r"^(?:here(?:'s| is)[^:\n]{0,40}translation[^:\n]{0,40}|(?:english )?translation|translated text)\s*:\s*", "", t, flags=re.I)
    if len(t) > 1 and (t[0], t[-1]) in (('"', '"'), ("\u201c", "\u201d"), ("'", "'")) and t[0] not in t[1:-1]:
        t = t[1:-1].strip()
    return t


def translation_ok(source: str, out: str, target: str) -> bool:
    """A plausible translation into target: not empty, not an unchanged copy, in the target's script without stray
    letters from a third script, and not so long that the model answered the text instead of translating it."""
    if not out.strip():
        return False
    letters = [script_of(c) for c in _strip(out)]
    letters = [s for s in letters if s]
    if not letters:
        return not any(c.isalpha() for c in _strip(source))
    want = LANGUAGES[target][1]
    ok = {"Kana": {"Kana", "Han"}}.get(want, {want})
    here = {script_of(c) for c in source}
    if set(letters) - ok - here - {"Latin"}:
        return False
    if target == "en" and len(out) > len(source) * (6 if here & CJK else 2.5) + 60:
        return False
    share = sum(s in ok for s in letters) / len(letters)
    if share < (0.9 if want == "Latin" else 0.3):
        return False
    return len(source.split()) < 4 or out.strip().lower() != source.strip().lower()


def confirmation(code: str, prompt: str) -> str:
    return f"{LANGUAGES[code][2]} {prompt}"


def prepare(text: str, translate: Translate | None = None, skim: Callable[[str], dict[str, Any]] | None = None,
            language: str | None = None, english: str | None = None) -> dict[str, Any]:
    """Detect the language and build the standardized English prompt with a confirmation in the user's language.

    skim is Skimmer's skim function (Skimmer's keyword rules trim the English prompt); without it only spaces are tidied.
    When the translation is missing or not usable, "ok" is False and "standardized" is the user's original text.
    """
    text = (text or "").strip()
    found = detect(text)
    forced = language_code(language)
    if forced:
        found = {"code": forced, "name": language_name(forced), "script": LANGUAGES[forced][1], "confidence": 1.0, "method": "given"}
    res: dict[str, Any] = {"ok": True, "language": found, "original": text, "standardized": text, "keywords": [], "removed": [],
                           "confirmation": "", "translated": False, "note": ""}
    code = found["code"]
    if code is None:
        res["note"] = "no letters to detect a language from"
        return res
    body, missing = text, []
    if code != "en":
        if english is None:
            try:
                english = translate(text, code, "en") if translate else None
            except Exception as exc:  # noqa: BLE001 - a failed translation falls back to the user's own text
                res["note"] = f"translation failed: {exc}"
        english = tidy(english or "")
        if not translation_ok(text, english, "en"):
            res["ok"] = False
            res["note"] = res["note"] or ("no usable English translation" if translate else "no translator given: pass the English text")
            return res
        body = english
        res["translated"] = True
        low = ascii_digits(body).lower()
        missing = [k for k in must_keep(text, found["script"]) if k.lower() not in low]
    sk = skim(body) if skim else None
    res["standardized"] = (sk or {}).get("skimmed") or " ".join(body.split())
    res["keywords"] = list((sk or {}).get("keywords", [])) + missing
    if missing:  # parts of the original that the translation dropped
        res["standardized"] += " (keep exactly: " + ", ".join(missing) + ")"
    res["removed"] = (sk or {}).get("removed", [])
    res["confirmation"] = confirmation(code, res["standardized"])
    return res


def translate_back(text: str, code: str, translate: Translate, limit: int = 1500) -> tuple[str, bool]:
    """Translate English text into the user's language. Code blocks stay as they are. A part whose translation is
    not usable stays in English. Returns (text, everything_translated)."""
    if code == "en" or not (text or "").strip():
        return text, True
    out, complete = [], True
    pos = 0
    for m in re.finditer(r"(```|~~~).*?(?:\1|\Z)", text, re.S):
        out.append(("text", text[pos:m.start()]))
        out.append(("code", m.group(0)))
        pos = m.end()
    out.append(("text", text[pos:]))
    done = []
    for kind, part in out:
        if kind == "code":
            done.append(part)
            continue
        for chunk in _chunks(part, limit):
            core = chunk.strip()
            if not any(c.isalpha() for c in core):
                done.append(chunk)
                continue
            try:
                new = tidy(translate(core, "en", code))
                good = translation_ok(core, new, code)
            except Exception:  # noqa: BLE001 - keep the English part when the model fails
                new, good = core, False
            complete = complete and good
            lead = chunk[: len(chunk) - len(chunk.lstrip())]
            tail = chunk[len(chunk.rstrip()):]
            done.append(lead + (new if good else core) + tail)
    return "".join(done), complete


def _chunks(text: str, limit: int) -> list[str]:
    out, cur = [], ""
    for para in re.split(r"(?<=\n)(?=\s*\n)", text):
        if cur.strip() and len(cur) + len(para) > limit:
            out.append(cur)
            cur = ""
        cur += para
    if cur:
        out.append(cur)
    return out


def _load_skim() -> Callable[[str], dict[str, Any]] | None:
    """Skimmer's skim function from the sibling Skimmer skill, when this script runs inside a SkilLab-SKILLS checkout."""
    import importlib.util

    p = Path(__file__).resolve().parents[4] / "sentinel" / "meta" / "skimmer" / "scripts" / "skimmer.py" if len(Path(__file__).resolve().parents) > 4 else None
    if not p or not p.is_file():
        return None
    spec = importlib.util.spec_from_file_location("skillab_skimmer", p)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.skim


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdin, sys.stdout):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description="Polyglot: detect a request's language and build a standardized English prompt.")
    ap.add_argument("action", choices=["detect", "prepare", "languages", "config"])
    ap.add_argument("text", nargs="*", help="The request (or read from stdin)")
    ap.add_argument("--english", help="Your English translation of the request (prepare)")
    ap.add_argument("--language", help="Language code or name instead of detection")
    a = ap.parse_args(argv)
    if a.action == "config":
        res: Any = {**load_config(), "config_path": str(config_path())}
    elif a.action == "languages":
        res = {c: n for c, (n, _, _) in LANGUAGES.items()}
    else:
        text = " ".join(a.text) if a.text else sys.stdin.read()
        res = detect(text) if a.action == "detect" else prepare(text, skim=_load_skim(), language=a.language, english=a.english)
    print(json.dumps(res, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
