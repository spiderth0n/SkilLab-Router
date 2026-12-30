"""Hallucination Guard: check the claims in an output against local facts before it passes (standard library only, every OS).

It finds checkable claims (skill names and ids, tiers, counts, MCP tools, commands, versions, links and known facts),
compares each one with the local skill catalog and manifests, and reports it as:

    verified    a local source confirms it
    unverified  no local source covers it
    conflict    a local source contradicts it (for example a skill id that is not in the catalog)

The verdict is "flag" when any claim conflicts (or, in strict mode, is unverified), else "pass". It is deterministic,
uses fixed rules, never goes online and never edits the text it checks. Prose that makes no recognisable claim is not judged.

    python hallucination_guard.py check "I used the cold-email skill from the handy tier."
    python hallucination_guard.py check --file reply.md --manifest skills.manifest.json --json
"""
from __future__ import annotations

import argparse
import difflib
import gzip
import json
import os
import re
import sys
from pathlib import Path
from typing import Any

TIERS = ("handy", "coding", "architecture", "sentinel")
OWNER = "spiderth0n"
REPOS = ("SkilLab", "SkilLab-Router", "SkilLab-SKILLS", "SkilLab-hub", "SkilLab-test", "SkilLab-Ved", "SkilLab-MalSkill",
         "SkilLab-SupTools", "SkilLab-Firebox", "SkilLab-Firecracker")
ON, OFF = ("1", "on", "true", "yes"), ("0", "off", "false", "no")

_SLUG = r"[a-z0-9]+(?:-[a-z0-9]+)+"
_TIER = r"(?P<tier>handy|coding|architecture|sentinel)"
_NUM = (r"(?:\b(?P<q>about|around|roughly|approximately|nearly|almost|over|more than|at least)\s+)?"
        r"(?<![\w.,-])(?P<n>\d{1,3}(?:,\d{3})+|\d+)(?P<plus>\+)?")
_SENTENCE = re.compile(r"\n+|(?<=[.!?])\s+")
_CONTEXT = re.compile(r"\b(?:library|catalog(?:ue)?|skillab|tiers?|manifest|in total|altogether)\b", re.I)
_SUBSET = re.compile(r"\b(?:found|match\w*|relevant|recommend\w*|suggest\w*|top|picked|chose|selected|these|need|try|tried|used|ran|"
                     r"applied|best|first|closest)\b|\bskills?\s+(?:for|that|which|about|to)\b", re.I)
_NEW = re.compile(r"\b(?:create|creat(?:ed|ing)|build|draft\w*|propos\w*|scaffold\w*|new|write a|name it|could be called)\b", re.I)
_ABSENT = re.compile(r"\bno (?:such )?skill\b|\b(?:does not|doesn't|do not|don't) exist\b|\b(?:is not|isn't|not) (?:in|part of) the "
                     r"(?:catalog(?:ue)?|library)\b|\bnot a (?:real )?skill\b", re.I)
_NO_SKILL_NAMED = re.compile(r"\bno (?:such )?skill\s+(?:(?:named|called|with the (?:name|id))\s+)?[`\"'*]*$", re.I)
_IS_ABSENT = re.compile(r"^[`\"'*\s]*(?:skill\s+)?(?:(?:does not|doesn't) exist|(?:is not|isn't) (?:in|part of) the (?:catalog(?:ue)?|library)|is not a (?:real )?skill)\b", re.I)
_USE = re.compile(r"\b(?:use|uses|used|using|run|ran|running|routed? to|via|with|called|picked|chose|try|invoke\w*)\s+(?:the\s+|our\s+)?$", re.I)

# A skill reference, strongest form first. "strong" forms are clearly meant as a skill name.
_REFS = [
    ("path", re.compile(r"\bskills/(?P<tier>handy|coding|architecture|sentinel)/(?P<cat>[\w-]+)/(?P<id>[a-z0-9][\w-]*)")),
    ("strong", re.compile(r"\bskill(?:\s+(?:id|named|called|name)|\s*:|\s+id\s*:)+\s*[`\"'*]{0,2}(?P<id>" + _SLUG + r")", re.I)),
    ("strong", re.compile(r"\bskill\s+(?:named|called)\s+[`\"'](?P<id>[a-z0-9][a-z0-9-]*)[`\"']", re.I)),
    ("strong", re.compile(r"\bskill\s+[`\"'*]{1,2}(?P<id>" + _SLUG + r")[`\"'*]{1,2}", re.I)),
    ("strong", re.compile(r"[`\"'*]{1,2}(?P<id>" + _SLUG + r")[`\"'*]{1,2}\s+(?:sentinel\s+|handy\s+|coding\s+|architecture\s+)?skill\b", re.I)),
    ("weak", re.compile(r"[`\"](?P<id>[a-z0-9]+)[`\"]\s+skill\b")),
    ("bare", re.compile(r"(?<![\w/.-])(?P<id>" + _SLUG + r")\s+skill\b")),
    ("known", re.compile(r"(?<![\w/.-])(?P<id>" + _SLUG + r")(?![\w/-])")),
]
_LIST = re.compile(r"\bskills?\s*(?::|(?:used|ran|run|applied)\b|are\b|such as\b|like\b|includ\w+|named\b|called\b)(?P<rest>.*)$", re.I)
_TITLE = re.compile(r"(?P<name>[A-Z][\w+&/()-]*(?:\s+(?:and|for|of|to|&|\(?[A-Z][\w+&/()-]*))+)\s+[Ss]kill\b")
_LEAD = re.compile(r"^(?:The|A|An|Use|Using|Try|Run|Our|Your|My|This|With|Via|Call|Ask|Open|I)\s+")
_AFTER_TIER = re.compile(r"^[`\"'*\s]*(?:skill\b)?[\s,]*(?:\(|:|-|\u2014|\||,|(?:is|was|lives|sits|belongs|comes|found)\b|(?:in|from|of)\b)[\s*`]*"
                         r"(?:(?:is|an?|the|in|from|to|part|of|under|skillab|skillab's|tier:?)\s+)*[`*\"]*" + _TIER
                         + r"\b(?!-)(?:/(?P<cat>[a-z0-9][\w-]*))?", re.I)
_AFTER_VERSION = re.compile(r"^[`\"'*\s]*(?:skill\b)?[\s,(]*(?:(?:is|at|on|now|currently|its)\s+)*(?:version\s*(?:is\s+)?|v)(?P<v>\d+(?:\.\d+){1,2})\b", re.I)
_BEFORE_TIER = re.compile(r"\b" + _TIER + r"(?:[- ]tier)?\s+skill\s+[`\"'*]*$", re.I)
_VERSION_OF = re.compile(r"\bversion\s+(?P<v>\d+(?:\.\d+){1,2})\s+of\s+(?:the\s+)?[`\"'*]*$", re.I)


def config_path() -> Path:
    env = os.environ.get("SKILLAB_HALLUCINATION_GUARD_CONFIG")
    return Path(env).expanduser() if env else Path.home() / ".skillab" / "hallucination-guard.json"


def load_config() -> dict[str, Any]:
    """Guard config: opt-in (off by default), from the config file, then SKILLAB_HALLUCINATION_GUARD[_STRICT]=on|off."""
    cfg: dict[str, Any] = {"enabled": False, "strict": False, "ignore": [], "facts": {}}
    try:
        data = json.loads(config_path().read_text(encoding="utf-8"))
        if isinstance(data, dict):
            cfg.update({k: v for k, v in data.items() if k in cfg and isinstance(v, type(cfg[k]))})
    except (OSError, ValueError):
        pass
    for key, name in (("enabled", "SKILLAB_HALLUCINATION_GUARD"), ("strict", "SKILLAB_HALLUCINATION_GUARD_STRICT")):
        env = os.environ.get(name, "").strip().lower()
        if env in ON or env in OFF:
            cfg[key] = env in ON
    return cfg


def facts_from_manifest(data: dict[str, Any]) -> dict[str, Any]:
    """Local facts from skills.manifest.json. The counts are recounted from the skill list, not trusted from a header."""
    skills = {s["id"]: {"name": s.get("name") or s["id"], "tier": s.get("tier") or "", "category": s.get("category") or "",
                        "version": str(s.get("version") or ""), "path": s.get("path") or ""}
              for s in data.get("skills") or [] if isinstance(s, dict) and s.get("id")}
    return make_facts(skills)


def make_facts(skills: dict[str, dict[str, str]], healers: int | None = None, tools: list[str] | None = None,
               commands: dict[str, dict[str, list[str]]] | None = None, versions: dict[str, str] | None = None) -> dict[str, Any]:
    """skills: id -> name, tier, category, version, path. tools, commands and versions: only what is known locally (None = unknown)."""
    return {"skills": skills, "names": {_plain(s["name"]): i for i, s in skills.items()}, "total": len(skills),
            "tiers": {t: sum(s["tier"] == t for s in skills.values()) for t in TIERS}, "healers": healers,
            "tools": tools, "commands": commands or {}, "versions": versions or {}}


def _plain(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", name.lower()).strip()


def _claim(kind: str, claim: str, status: str, evidence: str, expected: Any = None) -> dict[str, Any]:
    d = {"type": kind, "claim": claim.strip(), "status": status, "evidence": evidence}
    if expected is not None:
        d["expected"] = expected
    return d


def _count_ok(m: re.Match[str], actual: int) -> bool:
    n, q = int(m["n"].replace(",", "")), (m["q"] or "").lower()
    if m["plus"] or q in ("over", "more than", "at least"):
        return 0.8 * actual <= n <= actual
    if q:
        return abs(n - actual) <= 0.1 * actual
    return n == actual


def _count(kind: str, m: re.Match[str], actual: int, label: str) -> dict[str, Any]:
    ok = _count_ok(m, actual)
    return _claim(kind, m.group(0), "verified" if ok else "conflict", f"the local source has {actual:,} {label}", None if ok else actual)


def _missing(skill_id: str, facts: dict[str, Any]) -> str:
    near = difflib.get_close_matches(skill_id, list(facts["skills"]), n=1, cutoff=0.75)
    return "no skill with this name in the local catalog" + (f"; closest is {near[0]}" if near else "")


def _check_skills(text: str, facts: dict[str, Any], ignore: set[str]) -> list[dict[str, Any]]:
    skills, out = facts["skills"], []
    if not skills:
        return [_claim("skill", m["id"], "unverified", "no local catalog to check against")
                for kind, rx in _REFS[1:5] for m in rx.finditer(text)]
    absent, new = bool(_ABSENT.search(text)), bool(_NEW.search(text))
    talks_skills = bool(re.search(r"\bskills?\b|\btiers?\b", text, re.I))
    taken: list[tuple[int, int]] = []
    refs: list[tuple[int, int, str]] = []  # known skills with their place in the sentence

    def add_ref(sid: str, start: int, end: int, strength: str) -> None:
        if sid in ignore or sid.startswith("skillab-") or any(a < end and start < b for a, b in taken):
            return
        known = sid in skills
        if strength == "known" and not (known and talks_skills):
            return
        taken.append((start, end))
        if known:
            if absent and (_NO_SKILL_NAMED.search(text[:start]) or _IS_ABSENT.match(text[end:])):
                out.append(_claim("skill", sid, "conflict", "the text says it does not exist, but it is in the local catalog"))
            else:
                out.append(_claim("skill", sid, "verified", "found in the local catalog"))
            refs.append((start, end, sid))
        elif absent:
            out.append(_claim("skill", sid, "verified", "correctly described as not in the local catalog"))
        elif new:
            out.append(_claim("skill", sid, "unverified", "not in the local catalog; the text describes a new or proposed skill"))
        elif strength in ("strong", "path") or (strength == "bare" and (sid.count("-") >= 2 or _USE.search(text[:start]))):
            out.append(_claim("skill", sid, "conflict", _missing(sid, facts)))
        else:
            out.append(_claim("skill", sid, "unverified", "not in the local catalog; it may be ordinary wording"))

    for strength, rx in _REFS:
        for m in rx.finditer(text):
            sid = m["id"].lower()
            add_ref(sid, m.start("id"), m.end("id"), strength)
            if strength == "path" and sid in skills:
                want = skills[sid]["path"]
                got = f"skills/{m['tier']}/{m['cat']}/{sid}"
                if want and want != got:
                    out.append(_claim("path", got, "conflict", f"the local manifest lists {want}", want))
    lst = _LIST.search(text)
    if lst:
        for m in re.finditer(r"`(" + _SLUG + r")`", lst["rest"]):
            add_ref(m.group(1), lst.start("rest") + m.start(1), lst.start("rest") + m.end(1), "strong")
    for m in _TITLE.finditer(text):
        name = m["name"]
        while _LEAD.match(name):
            name = _LEAD.sub("", name, count=1)
        if " " not in name or any(a < m.end("name") and m.start("name") < b for a, b in taken):
            continue
        sid = facts["names"].get(_plain(name)) or (_plain(name).replace(" ", "-") if _plain(name).replace(" ", "-") in skills else None)
        start = m.end("name") - len(name)
        if not sid and not _USE.search(text[:start]) and not _USE.search(text[m.start("name"):start]):
            continue  # a heading or ordinary capitals, not a claim that a skill was used
        add_ref(sid or _plain(name).replace(" ", "-"), start, m.end("name"), "strong")
        if out and not sid:
            out[-1]["claim"] = name

    refs.sort()
    for i, (start, end, sid) in enumerate(refs):
        s = skills[sid]
        after = text[end:refs[i + 1][0] if i + 1 < len(refs) else len(text)]
        before = text[refs[i - 1][1] if i else 0:start]
        t = _AFTER_TIER.match(after) or _BEFORE_TIER.search(before)
        if t:
            tier = t["tier"].lower()
            cat = (t.groupdict().get("cat") or "").lower()
            ok = tier == s["tier"] and (not cat or cat == s["category"])
            want = s["tier"] + (f"/{s['category']}" if cat else "")
            out.append(_claim("tier", f"{sid} is in {tier}{'/' + cat if cat else ''}", "verified" if ok else "conflict",
                              f"the local catalog lists {sid} in {want}", None if ok else want))
        v = _AFTER_VERSION.match(after) or _VERSION_OF.search(before)
        if v:
            out.append(_version(sid, v["v"], s["version"]))
    return out


def _version(name: str, said: str, actual: str) -> dict[str, Any]:
    if not actual:
        return _claim("version", f"{name} {said}", "unverified", "no local version to compare with")
    ok = said == actual or actual.startswith(said + ".")
    return _claim("version", f"{name} {said}", "verified" if ok else "conflict", f"the local version is {actual}", None if ok else actual)


def _check_counts(text: str, facts: dict[str, Any]) -> list[dict[str, Any]]:
    out, used = [], []
    context, subset = bool(_CONTEXT.search(text)), bool(_SUBSET.search(text))

    def fresh(m: re.Match[str]) -> bool:
        n = int(m["n"].replace(",", ""))
        if (subset and n < 100) or any(a <= m.start("n") < b for a, b in used):
            return False
        used.append((m.start("n"), m.end("n")))
        return True

    if facts["skills"]:
        for rx in (_NUM + r"\s+" + _TIER + r"(?:[- ]tier)?\s+skills\b",
                   r"\b" + _TIER + r"(?:\s+tier)?\s+(?:has|have|holds?|contains?|includes?|with|counts?)\s+" + _NUM + r"\s+skills\b",
                   r"\b" + _TIER + r"(?:\s+tier)?\s*(?:[:=|]|\()?\s*" + _NUM + r"(?=\s*(?:skills\b|[,;|)]|\.?$|and\b))"):
            for m in re.finditer(rx, text, re.I):
                if re.search(r"\bskills\b", text, re.I) and (context or int(m["n"].replace(",", "")) >= 100) and fresh(m):
                    tier = m["tier"].lower()
                    out.append(_count("count", m, facts["tiers"][tier], f"{tier} skills"))
        for m in re.finditer(_NUM + r"\s+(?:(?:skillab|total|local|available|agent|ai)\s+)?skills\b(?!\s+in\s+the\s+[\w`-]+\s+category)", text, re.I):
            if context and fresh(m):
                out.append(_count("count", m, facts["total"], "skills in total"))
    if facts.get("healers"):
        for m in re.finditer(_NUM + r"\s+(?:sentinel\s+)?healers\b", text, re.I):
            if fresh(m):
                out.append(_count("count", m, facts["healers"], "healers"))
    if facts.get("tools") and re.search(r"\brouter\b", text, re.I):
        for m in re.finditer(_NUM + r"\s+(?:mcp\s+)?tools\b", text, re.I):
            if fresh(m):
                out.append(_count("count", m, len(facts["tools"]), "Router MCP tools"))
    return out


def _check_tools(text: str, facts: dict[str, Any]) -> list[dict[str, Any]]:
    out, tools = [], facts.get("tools")
    ours = bool(re.search(r"\b(?:skillab|router)\b", text, re.I))
    for m in re.finditer(r"`?\b(?P<a>[a-z][a-z0-9]*(?:_[a-z0-9]+)+)`?\s+(?:mcp\s+)?tool\b|\btool\s+(?:named\s+|called\s+)?`?(?P<b>[a-z][a-z0-9]*(?:_[a-z0-9]+)+)", text, re.I):
        name = m["a"] or m["b"]
        if tools and name in tools:
            out.append(_claim("tool", name, "verified", "listed in the local MCP tools"))
        elif tools and ours:
            out.append(_claim("tool", name, "conflict", "not one of the local Router MCP tools"))
        else:
            out.append(_claim("tool", name, "unverified", "no local source for this tool"))
    return out


def _check_commands(text: str, facts: dict[str, Any]) -> list[dict[str, Any]]:
    out = []
    for m in re.finditer(r"(?:`|^\s*(?:\$\s*)?)(?P<prog>skillab-[a-z]+)[ \t]+(?P<sub>[a-z][a-z-]*)(?P<rest>[^`\n]*)", text, re.M):
        cmds, label = facts["commands"].get(m["prog"]), f"{m['prog']} {m['sub']}"
        if m.group(0)[0] != "`" and not cmds:
            continue
        if not cmds:
            out.append(_claim("command", label, "unverified", f"no local command list for {m['prog']}"))
        elif m["sub"] in cmds:
            out.append(_claim("command", label, "verified", "a local command"))
            flags = re.findall(r"(?<!\S)(--[a-z][a-z-]*)", re.sub(r"\"[^\"]*\"|'[^']*'", "", m["rest"]))
            for flag in flags:
                if cmds[m["sub"]] and flag != "--help" and flag not in cmds[m["sub"]]:
                    out.append(_claim("command", f"{label} {flag}", "conflict", f"{label} has no {flag} option"))
        elif m.group(0)[0] == "`" or "$" in m.group(0)[:4]:
            out.append(_claim("command", label, "conflict", f"{m['prog']} has no {m['sub']} command"))
    return out


def _check_links(text: str, facts: dict[str, Any]) -> list[dict[str, Any]]:
    out, known = [], {r.lower() for r in REPOS}
    paths = {s["path"].lower() for s in facts["skills"].values() if s["path"]}
    for raw in dict.fromkeys(re.findall(r"https?://[^\s<>\"'`)\]]+", text)):
        url = raw.rstrip(".,;:!?*")
        m = re.match(r"https?://(?:www\.)?github\.com/" + OWNER + r"/([\w.-]+)(?:/(?:tree|blob)/[^/]+/(skills/[\w-]+/[\w-]+/[\w-]+))?", url, re.I)
        if not m or not (m[1].lower().startswith("skillab")):
            out.append(_claim("link", url, "unverified", "no local source for this link (links are never opened)"))
        elif re.sub(r"\.git$", "", m[1].lower()) not in known:
            out.append(_claim("link", url, "conflict", f"{m[1]} is not a known SkilLab repo"))
        elif m[2] and paths and m[2].lower() not in paths:
            out.append(_claim("link", url, "conflict", "the skill path is not in the local manifest"))
        else:
            out.append(_claim("link", url, "verified", "a known SkilLab repo" + (" and skill path" if m[2] else "")))
    return out


def _check_known(text: str, facts: dict[str, Any], known: dict[str, Any]) -> list[dict[str, Any]]:
    out = []
    for name, actual in facts.get("versions", {}).items():
        for m in re.finditer(r"(?<![\w/-])" + re.escape(name) + r"`?\s+(?:is\s+)?(?:at\s+)?(?:version\s+|v)(\d+(?:\.\d+){1,2})", text, re.I):
            out.append(_version(name, m[1], actual))
    for key, value in known.items():
        for m in re.finditer(r"\b" + re.escape(str(key)) + r"\s*(?:is|are|was|=|:)\s*(?P<v>[^;\n]+)", text, re.I):
            want, said = str(value).strip().lower(), m["v"].strip(" `\"'*").lower()
            ok = re.match(re.escape(want) + r"(?![\w]|[.,]\d)", said) is not None
            out.append(_claim("fact", m.group(0).rstrip("."), "verified" if ok else "conflict", f"the known fact is {value}", None if ok else value))
    return out


def check(text: str, facts: dict[str, Any], strict: bool = False, ignore: list[str] | None = None,
          known: dict[str, Any] | None = None) -> dict[str, Any]:
    """Check one text against local facts and return the report with the verdict. The text itself is not changed."""
    text, skip = text or "", {str(i).lower() for i in ignore or []}
    found = _check_commands(text, facts) + _check_links(text, facts)
    prose = re.sub(r"https?://[^\s<>\"'`)\]]+", " ", text)
    for sentence in filter(None, (p.strip() for p in _SENTENCE.split(prose))):
        found += (_check_skills(sentence, facts, skip) + _check_counts(sentence, facts) + _check_tools(sentence, facts)
                  + _check_known(sentence, facts, known or {}))
    claims, seen = [], set()
    for c in found:
        key = (c["type"], c["claim"].lower(), c["status"])
        if key not in seen and c["claim"].lower() not in skip:
            seen.add(key)
            claims.append(c)
    return report(claims, strict)


def report(claims: list[dict[str, Any]], strict: bool = False) -> dict[str, Any]:
    counts = {k: sum(c["status"] == k for c in claims) for k in ("verified", "unverified", "conflict")}
    flagged = bool(counts["conflict"] or (strict and counts["unverified"]))
    if not claims:
        summary = "No checkable claims were found, so the output passes unchecked."
    else:
        summary = (f"{'Flagged' if flagged else 'Passed'}: {counts['verified']} verified, {counts['unverified']} unverified, "
                   f"{counts['conflict']} in conflict.")
    return {"verdict": "flag" if flagged else "pass", "summary": summary, "strict": bool(strict), "counts": counts, "claims": claims,
            "next_options": (["Correct the flagged claims and check again", "Show the evidence for each claim", "Send it anyway with a warning"]
                             if flagged else ["Send the output", "Check again in strict mode", "Check another output"])}


def find_manifest(start: Path | None = None) -> Path | None:
    env = os.environ.get("SKILLAB_SKILLS_PATH")
    roots = ([Path(env).expanduser()] if env else []) + list((start or Path(__file__)).resolve().parents)
    return next((r / "skills.manifest.json" for r in roots if (r / "skills.manifest.json").is_file()), None)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Hallucination Guard: check an output's claims against the local skill catalog")
    ap.add_argument("action", choices=["check", "config"])
    ap.add_argument("text", nargs="*", help="The output to check (default: stdin)")
    ap.add_argument("--file", help="Read the output from a file")
    ap.add_argument("--manifest", help="skills.manifest.json (or .json.gz); default: the one in this checkout")
    ap.add_argument("--strict", action="store_true", help="Flag unverified claims too")
    ap.add_argument("--fail-on-flag", action="store_true", help="Exit with code 1 when the verdict is flag")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    cfg = load_config()
    if a.action == "config":
        print(json.dumps({**cfg, "config_path": str(config_path())}, indent=2))
        return 0
    path = Path(a.manifest).expanduser() if a.manifest else find_manifest()
    if path is None:
        ap.error("no skills.manifest.json found; pass --manifest")
    raw = path.read_bytes()
    data = json.loads((gzip.decompress(raw) if path.suffix == ".gz" else raw).decode("utf-8"))
    text = Path(a.file).read_text(encoding="utf-8") if a.file else (" ".join(a.text) if a.text else sys.stdin.read())
    res = check(text, facts_from_manifest(data), a.strict or cfg["strict"], cfg["ignore"], cfg["facts"])
    if a.json:
        print(json.dumps(res, indent=2, ensure_ascii=False))
    else:
        print(f"Verdict: {res['verdict'].upper()}\n{res['summary']}")
        for c in res["claims"]:
            print(f"- {c['status']}: {c['claim']} ({c['evidence']})")
    return 1 if a.fail_on_flag and res["verdict"] == "flag" else 0


if __name__ == "__main__":
    sys.exit(main())
