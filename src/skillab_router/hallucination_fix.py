#!/usr/bin/env python3
"""Hallucination Fix: find invented content in generated questions or a seed profile, then correct or quarantine it.

It works on what SkilLab-RAID produces, or on anything with the same shape: a person's answers, the questions asked, and
the seed profile built from the answers. Every slot in a question, every style signal and every personal keyword must
point at the person's own words. What can be repaired from those words is corrected. The rest goes to quarantine.
Standard library only, offline, deterministic: it never guesses a replacement.

    python hallucination_fix.py check record.json          # or - for stdin
    python hallucination_fix.py text "When you use Excel, who checks it?" --answer "I keep a paper notebook."

record.json: {"answers": [{"id", "text"}], "questions": [{"id", "text", "template", "slots", "fallback"}], "seed": {...}}
"""
from __future__ import annotations

import argparse
import copy
import json
import re
import sys
from pathlib import Path
from typing import Any

NEXT = ["Use the corrected version", "Show what was quarantined and why", "Check another question or profile"]

# Words around a span that mean "this is not a fact about the speaker".
NEGATED = re.compile(r"\b(?:not(?!\s+only)|never|no longer|without|avoid|avoided|stopped|quit|gave up|used to|instead of|rather than|"
                     r"don'?t|do not|doesn'?t|didn'?t|won'?t|can'?t|cannot|isn'?t|haven'?t|hate|no)\b", re.I)
UNREAL = re.compile(r"\b(?:maybe|might|wish|if i had|thinking (?:of|about)|would like to|want to try|should probably|planning to)\b", re.I)
OTHERS = re.compile(r"\b(?:he|she|they|boss|manager|colleagues?|co-?workers?|partner|husband|wife|accountant|assistant|clients?|"
                    r"customers?|neighbou?r|friend|son|daughter|sister|brother|mother|father|mum|mom|dad|cousin|nurse|doctor|teacher|everyone else|other people|someone)\b[^,]*?\b(?:use[sd]?|using|keeps?|kept|"
                    r"likes?|prefers?|has|have|had|sends?|sent|does|do|did|works?|writes?|wants?)\b", re.I)
NAMED_OTHER = re.compile(r"\b(?i:my|our|the) \w+ (?:uses|likes|prefers|wants|works|writes)\b|^\s*(?!I\b)[A-Z][a-z]+\s+(?:uses|used|keeps|likes|prefers|has|sends|works|writes)\b")
SUBJECT = re.compile(r"\b(?:i|i'm|i've|we|we're|we've|my|our|me)\b", re.I)
CLAUSE = re.compile("[^.!?;,\n\u0964\u060c\u061f\u061b]+[.!?;,\n\u0964\u060c\u061f\u061b]*")
# The rules above are English. A host that knows more languages sets this to a function (text, clause) -> denied or about someone else.
NATIVE: Any = None
WORD = re.compile(r"[^\W_][\w'&/-]*")
STOP = set("a an and any are as at be been before but by can could did do does each else ever first for from get give go had has have how i if in "
           "into is it its just let like look make may me more most much my next no not of on once one or our out over own people person say "
           "said same see so some someone something tell than that the their them then there these they thing things this those through time "
           "to too up us use used usual usually very was way we well were what when where which while who whom whose why will with word words "
           "work would you your yours yourself".split())
CLAIM = re.compile(r"\b(?:your|you(?:'re|'ve| are| have)?)\b", re.I)


def _norm(s: str) -> str:
    return " ".join(str(s).replace("\u2019", "'").lower().split())


def _clauses(text: str) -> list[tuple[int, int, str]]:
    out = []
    for m in CLAUSE.finditer(text):
        s = m.start()
        for part in re.split(r"(\bbut\b|\bthough\b)", m.group()):
            if part and part.lower() not in ("but", "though"):
                out.append((s, s + len(part), part))
            s += len(part)
    return out


def claimable(text: str, start: int, end: int) -> bool:
    """True when text[start:end] is something the speaker says about themselves (not denied, wished for or about others)."""
    text = text.replace("\u2019", "'")
    bad = False
    for s, e, part in _clauses(text):
        fresh = bool(SUBJECT.search(part)) or s == 0 or text[:s].rstrip()[-1:] in ".!?\n\u0964\u061f" or text[:s].rstrip().lower().endswith(("but", "though"))
        own = bool(NEGATED.search(part) or UNREAL.search(part) or OTHERS.search(part) or NAMED_OTHER.search(part) or (NATIVE and NATIVE(text, part)))
        bad = own if fresh else (bad or own)      # "I don't use Excel, Word or Sheets": the list stays denied
        if s <= start < e:
            return not bad
    return False


def find_claimable(text: str, phrase: str) -> tuple[int, int] | None:
    """First place where the speaker claims this phrase, or None. A later denial of the same phrase wins."""
    hit = None
    for m in re.finditer(r"(?<!\w)" + re.escape(phrase) + r"(?!\w)", text, re.I):
        if not claimable(text, *m.span()):
            hit = None
        elif hit is None:
            hit = m.span()
    return hit


def still_true(answers: dict[str, str], phrase: str) -> bool:
    """The last answer that mentions the phrase decides: "I stopped using Excel" cancels an earlier "I use Excel"."""
    ok = False
    for text in answers.values():
        if re.search(r"(?<!\w)" + re.escape(phrase) + r"(?!\w)", text, re.I):
            ok = find_claimable(text, phrase) is not None
    return ok


def taken_back(answers: dict[str, str], answer_id: str, phrase: str) -> bool:
    """True when a later answer denies something in this phrase, so quoting it would present old news as fact."""
    ids = list(answers)
    later = [answers[k] for k in ids[ids.index(answer_id) + 1:]] if answer_id in answers else []
    words = [w for w in WORD.findall(phrase) if len(w) > 2 and w.lower() not in STOP]
    return any(re.search(r"(?<!\w)" + re.escape(w) + r"(?!\w)", t, re.I) and not find_claimable(t, w) for t in later for w in words)


def _find(where: str, what: str, status: str, reason: str, action: str) -> dict[str, str]:
    return {"where": where, "content": what, "status": status, "reason": reason, "action": action}


def _slot_problem(slot: dict[str, Any], answers: dict[str, str]) -> str:
    text = answers.get(str(slot.get("answer_id")))
    if text is None:
        return "it points at an answer that does not exist"
    s, e = slot.get("start"), slot.get("end")
    if not (isinstance(s, int) and isinstance(e, int) and 0 <= s < e <= len(text)):
        return "it has no position in the answer"
    if _norm(text[s:e]) != _norm(slot.get("text", "")):
        return "the answer does not say this"
    if not claimable(text, s, e):
        return "the person denied it, wished for it or said it about someone else"
    if not find_claimable(text, text[s:e]) or taken_back(answers, str(slot.get("answer_id")), text[s:e]):
        return "the person took it back in a later answer"
    return ""


def render(template: str, slots: list[dict[str, Any]]) -> str:
    out = template
    for s in slots:
        out = out.replace("{" + str(s["slot"]) + "}", str(s["text"]))
    return out


def unsupported(text: str, answers: dict[str, str], known: str = "") -> list[str]:
    """Words in "you ..." sentences that appear neither in the claimable part of an answer nor in the known wording."""
    ok = {w.lower() for w in WORD.findall(known)}
    for a in answers.values():
        ok |= {m.group().lower() for m in WORD.finditer(a) if claimable(a, *m.span())}
    bad: list[str] = []
    for sent in re.split(r"(?<=[.!?])\s+", text):
        if not CLAIM.search(sent):
            continue
        for i, w in enumerate(WORD.findall(sent)):
            lw = w.lower()
            if lw in ok or lw in STOP or lw.rstrip("s") in ok or lw + "s" in ok or CLAIM.fullmatch(w):
                continue
            if known == "" and not (w[:1].isupper() and i) and not re.search(
                    r"\b(?:your|you (?:use|keep|like|prefer|have|own|write in|work in))\s+(?:\w+\s+){0,2}" + re.escape(w) + r"\b", sent, re.I):
                continue        # plain wording of the question, not a claim about the person
            bad.append(w)
    return list(dict.fromkeys(bad))


def fix_question(q: dict[str, Any], answers: dict[str, str]) -> tuple[dict[str, Any] | None, list[dict[str, str]]]:
    """Return (question to ask or None, findings). Corrects from the answers, then the fallback wording, else None."""
    qid, slots = str(q.get("id", "question")), list(q.get("slots") or [])
    findings: list[dict[str, str]] = []
    if "template" in q:
        fixed = []
        for s in slots:
            why = _slot_problem(s, answers)
            if not why:
                fixed.append(s)
                continue
            src = answers.get(str(s.get("answer_id")), "")
            span = find_claimable(src, str(s.get("text", ""))) if s.get("text") else None
            if span is None:
                findings.append(_find(qid, str(s.get("text", "")), "invented", why, "removed"))
                fixed = None
                break
            fixed.append({**s, "text": src[span[0]:span[1]], "start": span[0], "end": span[1]})
            findings.append(_find(qid, str(s["text"]), "misquoted", why, "corrected"))
        if fixed is not None:
            want = render(str(q["template"]), fixed)
            if "{" not in want:
                if _norm(want) != _norm(q.get("text", "")):
                    extra = [w for w in WORD.findall(str(q.get("text", ""))) if w.lower() not in {x.lower() for x in WORD.findall(want)}]
                    findings.append(_find(qid, " ".join(extra) or str(q.get("text", "")), "invented", "not in the template or the answers", "corrected"))
                    return {**q, "text": want, "slots": fixed}, findings
                return {**q, "slots": fixed}, findings
            findings.append(_find(qid, want, "unfilled", "a slot has no source", "removed"))
    else:
        bad = unsupported(str(q.get("text", "")), answers, str(q.get("known", "")))
        if not bad:
            return dict(q), []
        findings.append(_find(qid, ", ".join(bad), "invented", "no answer says this", "removed"))
    if q.get("fallback"):
        for f in findings:
            f["action"] = "corrected" if f["action"] == "removed" else f["action"]
        return {**q, "text": q["fallback"], "template": q["fallback"], "slots": []}, findings
    for f in findings:
        f["action"] = "quarantined"
    return None, findings


def _signal_problem(sig: dict[str, Any], answers: dict[str, str], rules: dict[str, str]) -> str:
    ref = str((sig.get("provenance") or {}).get("item_ref", ""))
    text = answers.get(ref.rsplit("/", 1)[-1])
    if text is None:
        return "no answer behind it"
    meta = sig.get("meta") or {}
    s, e = meta.get("start"), meta.get("end")
    if not (isinstance(s, int) and isinstance(e, int) and 0 <= s < e <= len(text)):
        return "no evidence span"
    if not claimable(text, s, e):
        return "the person denied it, wished for it or said it about someone else"
    rule = rules.get(f"{sig.get('kind')}:{sig.get('value')}")
    if rules and (rule is None or not re.search(rule, text[s:e], re.I)):
        return "the evidence does not support this label"
    return ""


def fix_seed(seed: dict[str, Any], answers: dict[str, str], rules: dict[str, str] | None = None) -> tuple[dict[str, Any], list, list]:
    """Return (clean seed, findings, quarantine). needs_rebuild is set when signals or traits went: modulate again."""
    out, findings, quarantine = copy.deepcopy(seed), [], []

    def drop(where: str, item: Any, label: str, why: str) -> None:
        findings.append(_find(where, label, "invented", why, "quarantined"))
        quarantine.append({"where": where, "item": item, "reason": why})

    if isinstance(out.get("signals"), list):
        keep = []
        for s in out["signals"]:
            why = _signal_problem(s, answers, rules or {})
            if why:
                drop("signals", s, f"{s.get('kind')}={s.get('value')}", why)
            else:
                keep.append(s)
        out["signals"] = keep
        have = {(s["kind"], s["value"]) for s in keep}
        prof = out.get("style_profile")
        if isinstance(prof, dict) and isinstance(prof.get("traits"), list):
            traits = []
            for t in prof["traits"]:
                if (t.get("kind"), t.get("value")) in have:
                    traits.append(t)
                else:
                    drop("style_profile.traits", t, f"{t.get('kind')}={t.get('value')}", "no answer supports this trait")
            prof["traits"] = traits
    if isinstance(out.get("personal_keywords"), list):
        words = []
        for k in out["personal_keywords"]:
            if still_true(answers, str(k)):
                words.append(k)
            else:
                drop("personal_keywords", k, str(k), "the person never claimed this word")
        out["personal_keywords"] = words
    if any(f["where"] != "personal_keywords" for f in findings):
        out["needs_rebuild"] = True      # scores were computed from content that is now gone
    return out, findings, quarantine


def _items(record: dict[str, Any], key: str) -> list[tuple[int, dict[str, Any]]]:
    """Numbered entries. Plain sentences are fine too: "I use a ledger" counts as {"text": "I use a ledger"}."""
    if not isinstance(record, dict) or not isinstance(record.get(key) or [], list):
        raise ValueError("send a JSON object with lists named answers and questions")
    got = [{"text": x} if isinstance(x, str) else x for x in record.get(key) or []]
    if not all(isinstance(x, dict) for x in got):
        raise ValueError(f"each of the {key} must be a sentence or an object with a text")
    return list(enumerate(got, 1))


def fix(record: dict[str, Any], rules: dict[str, str] | None = None) -> dict[str, Any]:
    """Check a whole record. verdict: clean, corrected or quarantined."""
    answers = {str(a.get("id", f"a{i}")): str(a.get("text", "")) for i, a in _items(record, "answers")}
    questions, findings, quarantine = [], [], []
    seen: dict[str, str] = {}
    for i, q in _items(record, "questions"):
        q = {"id": f"q{i}", **q}
        # A question may only use answers given before it, when the record says which ones those were.
        known = {k: v for k, v in answers.items() if k in q["after"]} if isinstance(q.get("after"), list) else answers
        good, found = fix_question(q, known)
        findings += found
        if good is None:
            quarantine.append({"where": str(q.get("id")), "item": q, "reason": found[-1]["reason"]})
        else:
            questions.append(good)
            seen[str(q.get("id"))] = good["text"]
    seed = None
    if isinstance(record.get("seed"), dict):
        seed, found, held = fix_seed(record["seed"], answers, rules or record.get("rules"))
        findings += found
        quarantine += held
    fixed_n = sum(f["action"] == "corrected" for f in findings)
    verdict = "quarantined" if quarantine else "corrected" if findings else "clean"
    summary = ("Hallucination Fix found nothing invented." if verdict == "clean" else
               f"Hallucination Fix corrected {fixed_n} and quarantined {len(quarantine)} invented item{'s' if fixed_n + len(quarantine) != 1 else ''}.")
    return {"verdict": verdict, "summary": summary, "findings": findings, "questions": questions, "seed": seed,
            "quarantine": quarantine, "next_options": NEXT}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("check", help="check a record of answers, questions and a seed profile")
    p.add_argument("record", help="JSON file, or - for stdin")
    p = sub.add_parser("text", help="check one question against the answers")
    p.add_argument("question")
    p.add_argument("--answer", action="append", default=[], help="something the person said (repeatable)")
    p.add_argument("--fallback", help="neutral wording to use when the question invents something")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    if a.cmd == "check":
        raw = sys.stdin.read() if a.record == "-" else Path(a.record).read_text(encoding="utf-8")
        rec = json.loads(raw)
    else:
        rec = {"answers": [{"id": f"a{i}", "text": t} for i, t in enumerate(a.answer, 1)],
               "questions": [{"id": "q1", "text": a.question, **({"fallback": a.fallback} if a.fallback else {})}]}
    rep = fix(rec)
    if a.json or a.cmd == "check":
        print(json.dumps(rep, indent=2, ensure_ascii=False))
    else:
        print("Summary: " + rep["summary"])
        for f in rep["findings"]:
            print(f"- {f['content']}: {f['reason']}. Action: {f['action']}.")
        for q in rep["questions"]:
            print("Ask: " + q["text"])
        print("Next options:")
        for i, o in enumerate(NEXT, 1):
            print(f"{i}. {o}")
    return 0 if rep["verdict"] == "clean" else 1


if __name__ == "__main__":
    raise SystemExit(main())
