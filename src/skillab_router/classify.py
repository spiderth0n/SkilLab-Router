"""Intent classification: a deterministic keyword classifier plus an optional LLM reranker.

The keyword classifier needs no network, no API key and no embeddings: it scores the request against the
catalog's names, categories, triggers and descriptions (BM25-style, see catalog.py), adds tier cues (coding,
architecture, sentinel words) and recognises conversational meta intents (help, list, repeat, cancel, follow-up).
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any

from .catalog import Catalog, Hit
from .textutil import token_set

META_PATTERNS: list[tuple[str, re.Pattern]] = [
    ("cancel", re.compile(r"^\s*(stop|cancel|never ?mind|forget it|abort|quit)\b", re.I)),
    ("repeat", re.compile(r"\b(say (that|it) again|repeat (that|it|the answer)|what did you (just )?say)\b|^\s*repeat\s*[.!?]*\s*$", re.I)),
    ("help", re.compile(r"^\s*(help( me)?|what can you do|how do(es)? (this|you) work|who are you)\s*[?.!]*\s*$|\bwhat (else )?can you do\b", re.I)),
    ("list", re.compile(r"\b(list|show( me)?|browse|which|what) (all |the |your |some )?(\w+ )?(skills|healers)\b", re.I)),
    ("greeting", re.compile(r"^\s*(hi|hello|hey|good (morning|afternoon|evening)|thanks|thank you|cheers)\b[\s\w]{0,12}[!.,]*\s*$", re.I)),
    ("followup", re.compile(
        r"^\s*(now |please |can you |could you )?(make it|shorter|longer|more (detail|detailed|formal|casual|concise)|less formal|simplify( it)?|"
        r"again|redo( it)?|rewrite (it|that)|try again|expand (on )?(it|that)|another (one|version)|same (thing )?for|continue|go on|tell me more)\b",
        re.I)),
]

TIER_CUES: dict[str, tuple[set[str], list[str]]] = {
    "coding": (
        token_set("code coding python javascript typescript java kotlin rust golang ruby php swift csharp c++ bug debug function "
                  "class method refactor unittest pytest jest endpoint sql query database docker kubernetes deploy ci git "
                  "repo commit react vue angular frontend backend compile script regex lint stacktrace exception error "
                  "library package npm pip api cli test tests"),
        ["pull request", "unit test", "stack trace", "code review", "type error", "merge conflict"],
    ),
    "architecture": (
        token_set("architecture architect architectural scalable scalability microservice microservices distributed cloud aws "
                  "azure gcp diagram diagrams adr tradeoff tradeoffs availability resilience latency throughput capacity "
                  "event-driven platform enterprise topology multi-region infrastructure blueprint c4"),
        ["system design", "trade-off", "high availability", "solution design", "reference architecture", "data platform"],
    ),
    "sentinel": (
        token_set("heal healer healing drift drifting hallucination hallucinating hallucinate overflow regression unclassified"),
        ["format loss", "context overflow", "test results", "skillab-test", "failing skill", "skill fails", "skill failed",
         "broken skill", "propose a patch", "skill keeps"],
    ),
}


# Strong architecture-intent signals (compared on stemmed tokens, so multi-word phrases are stemmed too).
ARCHITECTURE_SIGNALS: tuple[set[str], list[set[str]]] = (
    token_set("architecture architect architectural multi-tenant cqrs microservice microservices scalability scalable adr"),
    [token_set(p) for p in ("event sourcing", "event sourced", "system design", "high availability", "solution design",
                            "reference architecture", "trade-off", "trade-offs", "tradeoffs")],
)
# Implementation words: with these and no design/architect verb, an architecture term is about code, not design.
IMPLEMENTATION_WORDS = token_set("function bug debug fix refactor unittest pytest implement parse compile lint stacktrace "
                                 "exception regex snippet")
DESIGN_WORDS = token_set("design architect architecture architectural redesign")
ARCHITECTURE_BOOST = 3.0


def architecture_intent(text: str, cues: dict[str, int]) -> bool:
    """True when the request asks for system/solution design, so architecture-tier skills should be preferred."""
    if cues.get("sentinel", 0) > 0:
        return False
    toks = token_set(text)
    words, phrases = ARCHITECTURE_SIGNALS
    if not (toks & words or any(ph <= toks for ph in phrases)):
        return False
    if toks & IMPLEMENTATION_WORDS and not toks & DESIGN_WORDS:
        return False
    return True


# Task intents the lexical score gets wrong because a specialist skill happens to share a generic word
# ("python" in blender-python-addons, "pull request" in pull-request-writer, "email" in
# email-deliverability-engineer). When a rule matches, its skill is lifted to the top of the ranking.
# Each rule: (skill id, label, matcher). Matchers work on stemmed tokens.
OTHER_LANGUAGES = token_set(
    "javascript typescript java kotlin rust golang ruby php swift csharp c c++ scala elixir haskell dart lua "
    "powershell bash sql r matlab blender cuda fastapi django flask pyspark airflow pytorch tensorflow pandas")
PYTHON_TASK_WORDS = token_set("refactor refactoring pythonic async asyncio await typing hint hints annotation annotations "
                              "idiomatic injection docstring docstrings")
PYTHON_TASK_PHRASES = [token_set(p) for p in ("type hint", "type hints", "type annotations", "dependency injection")]
PY_FRAMEWORKS = token_set("blender cuda fastapi django flask pyspark airflow pytorch tensorflow pandas snowflake")
REVIEW_VERBS = token_set("review reviews reviewing reviewed check audit look")
WRITE_VERBS = token_set("write writes writing draft drafting create compose generate describe description summary")
PR_WORDS = token_set("pr pull merge")
PR_DOMAIN_WORDS = token_set("api security vulnerability vulnerabilities performance accessibility")
DELIVERY_WORDS = token_set("deliverability deliverable spf dkim dmarc bounce bounces inbox spam authentication smtp "
                           "sender reputation warmup transactional")
DATA_QUALITY_WORDS = token_set("check checks checking validate validates validation validating audit audit quality "
                               "clean cleaning cleanse profile profiling test tests verify verification")


def _has_phrase(toks: set[str], phrases: list[set[str]]) -> bool:
    return any(ph <= toks for ph in phrases)


def python_task_intent(text: str) -> bool:
    """General Python code work (refactor, async, type hints, idioms) with no framework or other language named."""
    toks = token_set(text)
    if "pythonic" in toks:
        return not toks & (OTHER_LANGUAGES - {"python"})
    task = bool(toks & PYTHON_TASK_WORDS) or _has_phrase(toks, PYTHON_TASK_PHRASES)
    if not task:
        return False
    if "python" in toks:
        return not toks & PY_FRAMEWORKS
    # "Make this function async": no language named, a code noun present.
    return bool(toks & {"async", "asyncio"}) and bool(toks & {"function", "method", "code", "class"}) \
        and not toks & OTHER_LANGUAGES


def pr_review_intent(text: str) -> bool:
    """Asks to review a pull request (not to write its description, and not a domain-specific review)."""
    toks = token_set(text)
    pr = bool(toks & PR_WORDS) or _has_phrase(toks, [token_set("pull request"), token_set("merge request")])
    if not pr or not toks & REVIEW_VERBS:
        return False
    if toks & WRITE_VERBS and "description" in toks:
        return False
    return not toks & PR_DOMAIN_WORDS


def email_campaign_intent(text: str) -> bool:
    """An email marketing campaign or email marketing content, not a deliverability/infrastructure question."""
    toks = token_set(text)
    if "email" not in toks or not toks & token_set("marketing campaign campaigns newsletter promotional promo"):
        return False
    return not toks & DELIVERY_WORDS


def data_quality_intent(text: str, cues: dict[str, int]) -> bool:
    """Data quality checks/validation on data, tables or pipelines (not designing a data architecture)."""
    toks = token_set(text)
    if not _has_phrase(toks, [token_set("data quality")]):
        return False
    if architecture_intent(text, cues) or toks & token_set("architecture architect design"):
        return False
    return True


TDD_SKILLS = {"test-driven-development", "tdd"}
TDD_WORDS = token_set("tdd test tests testing unittest pytest red-green red green coverage")
DEBUG_WORDS = token_set("bug bugs debug debugging fix fixes fixing error errors failing failure failures crash crashes "
                        "broken traceback stacktrace exception")
EXPLAIN_WORDS = token_set("explain explains explained understand explanation walkthrough describe meaning mean")
DEPLOY_WORDS = token_set("deploy deploying deployment deployed ship release install setup")
CLOUD_WORDS = token_set("azure aks eks gke aws gcp google amazon cloud")
AZURE_SDK_WORDS = token_set("azure sdk api app apps application python javascript typescript dotnet library client code")
TRANSLATE_WORDS = token_set("translate translates translated translation translating")
CODE_NOUNS = token_set("function method class code script module program")
HEAL_WORDS = token_set("heal healer healing repair fix failing fails failure broken")
MALICIOUS_WORDS = token_set("malicious malware malskill security unsafe exfiltrate exfiltration injection scan scanning "
                            "suspicious dangerous")


def off_intent(skill_id: str, text: str, cues: dict[str, int]) -> str | None:
    """Why a skill that shares words with the request is still the wrong kind of skill, or None."""
    toks = token_set(text)
    if skill_id in TDD_SKILLS and toks & DEBUG_WORDS and not toks & TDD_WORDS:
        return "tdd-not-asked"
    # "explain kubernetes deployment yaml" asks what a manifest means, not for a deployment.
    asks_deploy = bool(toks & DEPLOY_WORDS) and not toks & EXPLAIN_WORDS
    if skill_id.startswith("azure-kubernetes") and "kubernet" in toks and not asks_deploy and not toks & CLOUD_WORDS:
        return "deploy-not-asked"
    if toks & TRANSLATE_WORDS and "translat" not in skill_id:
        return "translate-metaphor"
    # The Azure translation skills build translation into an app; they are not for translating a text.
    if skill_id.startswith("azure-ai-translation") and toks & TRANSLATE_WORDS and not toks & AZURE_SDK_WORDS:
        return "translation-sdk-not-asked"
    if skill_id == "kql" and "kql" not in toks and "kusto" not in toks and "python" in toks and toks & CODE_NOUNS:
        return "kql-not-asked"
    if skill_id == "malskill" and cues.get("sentinel", 0) > 0 and toks & HEAL_WORDS and not toks & MALICIOUS_WORDS:
        return "malskill-not-asked"
    # audit-log mentions heal attempts and routing; it is only for requests about the audit log itself.
    if skill_id == "audit-log" and not audit_log_intent(text):
        return "audit-log-not-asked"
    return None


MALSKILL_CHECK_WORDS = token_set("malicious malware malskill unsafe suspicious dangerous scan scanning scans safe safety "
                                "safely exfiltrate exfiltration exfiltrates")
MALSKILL_TARGET_WORDS = frozenset("skill skills plugin plugins import importing imported imports".split())


def malskill_intent(text: str) -> bool:
    """A request to check a skill, plugin or import for malicious intent or safety, with no healing word needed."""
    # "skill"/"skills" are stop words, so look at the raw words for the target.
    raw = set(re.findall(r"[a-z]+", (text or "").lower()))
    return bool(token_set(text) & MALSKILL_CHECK_WORDS) and bool(raw & MALSKILL_TARGET_WORDS)


AUDIT_LOG_RE = re.compile(r"\baudit[- ]?(log|logs|logging|trail)\b", re.I)


def audit_log_intent(text: str) -> bool:
    """A request about the local audit log of skill runs, routing or healing (the audit-log Sentinel)."""
    return bool(AUDIT_LOG_RE.search(text or ""))


# The watching Sentinels stay out of ordinary searches like the healers, so a request has to name one or plainly ask
# for its job. I found out late that even "run cost sentinel" went to another skill.
WATCHING_RES: dict[str, re.Pattern] = {
    "rate-limit-guardian": re.compile(r"\b(session|token)s?('s)? (token )?(quota|budget)\b"
                                      r"|\bthrottle (this|the|my) session\b", re.I),
    "pii-scrubber": re.compile(r"\b(scrub|mask|redact|anonymi[sz]e|strip|remov(e|ing))\b.{0,30}"
                               r"\b(personal (data|details|information)|pii)\b|\bscrub\b.{0,20}\b(emails?|phone numbers?)\b", re.I),
    "drift-detector": re.compile(r"^(?=.*\bbaseline\b)(?=.*\b(skill|qg)\b)(?=.*\b(drift\w*|week\w*)\b)", re.I | re.S),
    "cost-sentinel": re.compile(r"\b(spend|spent|costs?|spending)\b.{0,20}\b(per|each|every|this|that) (skill|request)\b"
                                r"|\b(each|every|this|that|which) (skill|request)('s)? (really )?costs?\b", re.I),
}


def watching_intent(text: str) -> str | None:
    """The watching Sentinel this request names or plainly asks for. Writing code about the topic is not such a request."""
    text = text or ""
    named = next((sid for sid in WATCHING_RES if re.search(rf"\b{sid.replace('-', '[- ]')}\b", text, re.I)), None)
    if named or token_set(text) & (IMPLEMENTATION_WORDS | CODE_NOUNS):
        return named
    return next((sid for sid, rx in WATCHING_RES.items() if rx.search(text)), None)


# Debugging a program (not a deployed production system, a browser page or an MCP server) is a job for the
# general debugging skills, even when a specialist skill happens to mention "debug".
DEBUG_REQUEST_WORDS = token_set("debug debugging debugger bug bugs diagnose diagnosing troubleshoot troubleshooting "
                                "crash crashes traceback stacktrace")
DEBUG_OTHER_DOMAIN = token_set("mcp production browser ui frontend webpage website playwright selenium css react vue "
                               "performance slow latency memory kubernetes docker")
OTHER_CODE_LANGUAGES = OTHER_LANGUAGES - PY_FRAMEWORKS
# Writing general Python code (a function, script, module or CLI) belongs to the Python engineering skill when
# no framework, platform or other language is named.
PYTHON_CODE_VERBS = token_set("write writes writing create create implement implementing code coding build make "
                              "parse parsing read reading")
PYTHON_CODE_NOUNS = token_set("function function script module class code cli program snippet")
PLATFORM_WORDS = token_set("event sourcing sourced log logs azure aws gcp google snowflake kubernetes docker lambda "
                           "spark notebook agent agents sdk api")
# Dockerfiles and container images are Docker work unless a cloud platform is named.
DOCKER_WORDS = token_set("dockerfile dockerfiles docker dockerize dockerise containerize containerise container "
                         "containers")
DOCKER_PLATFORM_WORDS = token_set("azure aks aws gcp google amazon ecs eks cloud kubernetes kubernete")


def python_debug_intent(text: str) -> bool:
    """Debugging code, with Python named or no other language named."""
    toks = token_set(text)
    if not toks & DEBUG_REQUEST_WORDS or toks & DEBUG_OTHER_DOMAIN:
        return False
    if toks & (REVIEW_VERBS | PR_WORDS):     # reviewing code for bugs is a review, not a debugging session
        return False
    if "python" in toks:
        return not toks & (OTHER_CODE_LANGUAGES - {"python"})
    return not toks & OTHER_CODE_LANGUAGES


def python_code_intent(text: str) -> bool:
    """Writing general Python code: Python named, a code verb or code noun, no framework/platform/other language."""
    toks = token_set(text)
    if "python" not in toks or not (toks & PYTHON_CODE_VERBS or toks & PYTHON_CODE_NOUNS):
        return False
    if toks & DEBUG_REQUEST_WORDS:
        return False
    return not toks & (PY_FRAMEWORKS | PLATFORM_WORDS | (OTHER_CODE_LANGUAGES - {"python"}))


# Reading or parsing CSV data is general scripting work for the Python engineering skill. Skills that merely
# mention CSV as an input format (for example org-chart-fetch, whose trigger says "HR, CSV or directory data")
# otherwise win on the word "csv". Left alone when another language, a data library, a platform, or a
# CSV-consuming task (an org chart, a chart, an export, a log, a spreadsheet) is named.
CSV_WORDS = token_set("csv csvs tsv")
CSV_PARSE_VERBS = token_set("parse parsing parser parsers read reading load loading open opening import importing "
                            "extract process processing ingest convert")
CSV_OTHER_TASK = token_set("org organization organisation chart charts diagram hierarchy reporting hr employee "
                           "employees directory export exports log logs audit spreadsheet excel sheets dashboard "
                           "plot graph upload database sql table postgres postgresql mysql sqlite mongodb")


def csv_parse_intent(text: str) -> bool:
    """Parsing/reading CSV data, with no other language, data library, platform or CSV-consuming task named."""
    toks = token_set(text)
    if not toks & CSV_WORDS:
        return False
    if not (toks & CSV_PARSE_VERBS or "python" in toks):
        return False
    if toks & DEBUG_REQUEST_WORDS or toks & CSV_OTHER_TASK:
        return False
    return not toks & (PY_FRAMEWORKS | PLATFORM_WORDS | (OTHER_CODE_LANGUAGES - {"python"}))


def dockerfile_intent(text: str) -> bool:
    """A Dockerfile, Docker image or containerising, with no cloud platform named."""
    toks = token_set(text)
    return bool(toks & DOCKER_WORDS) and not toks & DOCKER_PLATFORM_WORDS and "python" not in toks


def intent_preferences(text: str, cues: dict[str, int]) -> list[tuple[str, str]]:
    """Skills to lift to the top for recognised task intents, as (skill id, label)."""
    # A healing request (heal/repair/fix/failing/broken ...) is left to the healers unless it asks about malice.
    healing = bool(token_set(text) & HEAL_WORDS) and not token_set(text) & token_set("malicious malware malskill")
    if malskill_intent(text) and not healing and not off_intent("malskill", text, cues):
        return [("malskill", "malskill-check")]
    if audit_log_intent(text):
        return [("audit-log", "audit-log")]
    if sid := watching_intent(text):
        return [(sid, "watching-sentinel")]
    if cues.get("sentinel", 0) > 0:
        return []
    out = []
    if python_task_intent(text):
        out.append(("python-engineering", "python-task"))
    if python_debug_intent(text):
        out.append(("diagnosing-bugs", "debug-code"))
    if python_code_intent(text):
        out.append(("python-engineering", "python-code"))
    if csv_parse_intent(text):
        out.append(("python-engineering", "csv-parse"))
    if dockerfile_intent(text):
        out.append(("docker-expert", "dockerfile"))
    if pr_review_intent(text):
        out.append(("pr-review-expert", "pr-review"))
    if email_campaign_intent(text):
        out.append(("email-sequence", "email-campaign"))
    if _has_phrase(token_set(text), [token_set("cold email"), token_set("cold emails"), token_set("cold outreach")]):
        out.append(("cold-email", "cold-email"))
    if data_quality_intent(text, cues):
        out.append(("data-quality-auditor", "data-quality"))
    return out


@dataclass
class Intent:
    kind: str  # "skill", "meta", "none"
    action: str = ""  # meta action, or "run" for skills
    tier: str | None = None
    confidence: float = 0.0
    ambiguous: bool = False
    candidates: list[Hit] = field(default_factory=list)
    tier_cues: dict[str, int] = field(default_factory=dict)
    reason: str = ""
    classifier: str = "keyword"

    @property
    def skill_id(self) -> str | None:
        return self.candidates[0].skill.id if self.kind == "skill" and self.candidates else None

    def to_dict(self) -> dict[str, Any]:
        return {"kind": self.kind, "action": self.action, "tier": self.tier, "confidence": round(self.confidence, 3),
                "ambiguous": self.ambiguous, "skill_id": self.skill_id, "tier_cues": self.tier_cues,
                "reason": self.reason, "classifier": self.classifier,
                "candidates": [h.to_dict() for h in self.candidates]}


def detect_meta(text: str) -> str | None:
    for name, pat in META_PATTERNS:
        if pat.search(text):
            return name
    return None


def tier_cues(text: str) -> dict[str, int]:
    toks = token_set(text)
    low = text.lower()
    out = {}
    for tier, (words, phrases) in TIER_CUES.items():
        n = len(toks & words) + sum(1 for p in phrases if p in low)
        if n:
            out[tier] = n
    return out


class KeywordClassifier:
    name = "keyword"

    def __init__(self, catalog: Catalog, min_score: float = 5.0, ambiguity_margin: float = 0.04,
                 allow_sentinel: bool = True, shortlist: int = 5):
        self.catalog = catalog
        self.min_score = min_score
        self.ambiguity_margin = ambiguity_margin
        self.allow_sentinel = allow_sentinel
        self.shortlist = shortlist

    def rank(self, text: str, cues: dict[str, int]) -> list[Hit]:
        include_sentinel = self.allow_sentinel and cues.get("sentinel", 0) > 0
        hits = self.catalog.search(text, limit=40, include_sentinel=include_sentinel)
        arch = architecture_intent(text, cues)
        if arch:
            # Architecture skills can score low on lexical overlap (e.g. "event sourcing" rarely appears in their
            # text), so pull the best architecture-tier matches in and boost the tier.
            seen = {h.skill.id for h in hits}
            hits += [h for h in self.catalog.search(text, limit=10, tier="architecture") if h.skill.id not in seen]
        for h in hits:
            bonus = cues.get(h.skill.tier, 0)
            if bonus:
                h.score *= 1 + 0.15 * min(bonus, 4)
                h.matched.append(f"tier:{h.skill.tier}")
            if arch and h.skill.tier == "architecture":
                h.score *= ARCHITECTURE_BOOST
                h.matched.append("intent:architecture")
        prefs = [(sid, label) for sid, label in intent_preferences(text, cues) if sid in self.catalog.by_id]
        if prefs:
            # Pull the preferred skills in even when they share no words with the request.
            seen = {h.skill.id for h in hits}
            for sid, _ in prefs:
                if sid not in seen:
                    pool = self.catalog.search(text, limit=len(self.catalog.skills))
                    hits += [h for h in pool if h.skill.id == sid] or [Hit(self.catalog.by_id[sid], 0.0, [])]
                    seen.add(sid)
        kept = []
        for h in hits:
            why = off_intent(h.skill.id, text, cues)
            if why:
                continue
            kept.append(h)
        hits = kept
        hits.sort(key=lambda h: (-h.score, h.skill.id))
        if prefs and hits:
            # The new general intents only correct a wrong leader. When the leader is already a fitting skill
            # (a debugging skill for a debugging request, a Docker skill for a Dockerfile), keep the ranking,
            # including an ambiguous shortlist the user is asked to choose from.
            leader = hits[0].skill.id
            fitting = {"debug-code": lambda i: "debug" in i or "bug" in i,
                       "python-code": lambda i: i == "python-engineering",
                       "csv-parse": lambda i: i == "python-engineering",
                       "dockerfile": lambda i: "docker" in i or "container" in i}
            prefs = [(sid, label) for sid, label in prefs
                     if sid == leader or label not in fitting or not fitting[label](leader)]
        if prefs:
            top = hits[0].score if hits else 0.0
            for sid, label in reversed(prefs):
                hit = next(h for h in hits if h.skill.id == sid)
                hit.score = max(hit.score, top * 1.1, self.min_score + 1.0)
                hit.matched.append(f"intent:{label}")
                hits.remove(hit)
                hits.insert(0, hit)
        return hits[: self.shortlist]

    def classify(self, text: str, allow_meta: bool = True) -> Intent:
        text = (text or "").strip()
        if not text:
            return Intent(kind="meta", action="help", reason="empty request")
        cues = tier_cues(text)
        if allow_meta:
            meta = detect_meta(text)
            if meta:
                return Intent(kind="meta", action=meta, tier=max(cues, key=cues.get) if cues else None,
                              confidence=1.0, tier_cues=cues, reason=f"matched the {meta} pattern")
        hits = self.rank(text, cues)
        if self.catalog.is_generic_negative(text):
            return Intent(kind="none", candidates=hits[:3], tier_cues=cues, confidence=0.0,
                          reason="looks like a general question the catalog's skills list as out of scope")
        if not hits or hits[0].score < self.min_score:
            return Intent(kind="none", candidates=hits, tier_cues=cues,
                          reason="no skill scored above the minimum", confidence=0.0)
        top = hits[0].score
        second = hits[1].score if len(hits) > 1 else 0.0
        margin = (top - second) / top if top else 0.0
        confidence = (top / (top + 6.0)) * (0.55 + 0.45 * margin)
        ambiguous = len(hits) > 1 and second >= self.min_score and margin < self.ambiguity_margin
        return Intent(kind="skill", action="run", tier=hits[0].skill.tier, confidence=confidence, ambiguous=ambiguous,
                      candidates=hits, tier_cues=cues,
                      reason=f"best match {hits[0].skill.id} (score {top:.1f}, margin {margin:.0%})")


class LLMClassifier:
    """Asks a provider to pick from the keyword shortlist. Falls back to the keyword result on any problem."""

    name = "llm"

    def __init__(self, keyword: KeywordClassifier, provider: Any):
        self.keyword = keyword
        self.provider = provider

    def classify(self, text: str, allow_meta: bool = True) -> Intent:
        base = self.keyword.classify(text, allow_meta=allow_meta)
        if base.kind != "skill" or len(base.candidates) < 2:
            return base
        lines = "\n".join(f"- id: {h.skill.id} | {h.skill.name} | {h.skill.description[:200]}" for h in base.candidates)
        messages = [
            {"role": "system", "content": "TASK: classify. Pick the single best skill for the user's request from the list. "
                                          'Reply with JSON only: {"skill_id": "<id or none>", "confidence": 0.0-1.0}.'},
            {"role": "user", "content": f"Request: {text}\nSkills:\n{lines}"},
        ]
        try:
            reply = self.provider.complete(messages, max_tokens=100, json_mode=True)
            data = json.loads(re.search(r"\{.*\}", reply.text, re.S).group(0))
            chosen = str(data.get("skill_id", "")).strip()
        except Exception:  # noqa: BLE001 - any provider problem falls back to the keyword result
            base.reason += "; LLM rerank failed, kept keyword choice"
            return base
        ids = [h.skill.id for h in base.candidates]
        if chosen in ids:
            idx = ids.index(chosen)
            base.candidates.insert(0, base.candidates.pop(idx))
            base.tier = base.candidates[0].skill.tier
            base.ambiguous = False
            try:
                base.confidence = max(base.confidence, float(data.get("confidence", 0)))
            except (TypeError, ValueError):
                pass
            base.classifier = "llm"
            base.reason = f"LLM picked {chosen} from the keyword shortlist"
        return base
