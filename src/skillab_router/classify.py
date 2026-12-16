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
        hits.sort(key=lambda h: (-h.score, h.skill.id))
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
