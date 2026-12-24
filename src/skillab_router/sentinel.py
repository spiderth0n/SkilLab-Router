"""The Sentinel failure-recovery path.

After every skill execution the router checks the attempt for the four classified failure modes the
SkilLab-SKILLS Sentinel tier heals (drift, hallucination, format loss, context overflow). A detection picks
the matching healer skill for the executed skill's tier (for example drift-healer-coding), applies that
healer's runtime repair (a targeted re-prompt or context compression), and retries. Anything that fits no
class goes to the self-expanding healer's review queue, where repeated signatures are clustered into a
proposal for a new healer. Proposals for permanent skill patches are written for human review and never
applied automatically, which matches the healers' own safety rules.
"""

from __future__ import annotations

import hashlib
import json
import re
import time
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .catalog import Catalog, Skill
from .executor import Attempt, PreparedCall
from .textutil import token_set, truncate_words, words

CLASSES = ("context_overflow", "format_loss", "drift", "hallucination")
HEALER_SLUG = {"context_overflow": "context-overflow", "format_loss": "format-loss", "drift": "drift", "hallucination": "hallucination"}
SELF_EXPANDING = "self-expanding-healer"
PLAYBOOK = {
    "drift": "Tighten the skill's 'When to use' and 'Not for' lines and turn the drifting step into a numbered instruction with a check.",
    "hallucination": "Require every fact to come from the input and add a case that fails on invented links, figures or sources.",
    "format_loss": "Pin the output shape with an explicit example and a final 'return only the JSON object' instruction.",
    "context_overflow": "Summarise long inputs before the main step and cap the response length in the instructions.",
    "unclassified": "Cluster similar failures and draft a new healer for review.",
}
DEFAULT_REQUIRED = ["summary", "response", "next_options"]
_URL = re.compile(r"https?://[^\s)\]\"'>]+")
_FIGURE = re.compile(r"(?:\$\s?\d[\d,.]*\s?[kKmMbB]?|\b\d[\d,.]*\s?%)")


@dataclass
class Detection:
    cls: str
    evidence: list[str]
    healer_id: str
    severity: str = "error"
    stage: str = "post"

    def to_dict(self) -> dict[str, Any]:
        return dict(self.__dict__)


@dataclass
class HealRecord:
    cls: str
    healer: dict[str, Any]
    strategy: str
    attempt: int
    proposal: str
    queued: bool = False

    def to_dict(self) -> dict[str, Any]:
        return dict(self.__dict__)


def healer_id_for(cls: str, tier: str | None) -> str:
    if cls not in HEALER_SLUG:
        return SELF_EXPANDING
    t = tier if tier in ("handy", "coding", "architecture") else "handy"
    return f"{HEALER_SLUG[cls]}-healer-{t}"


class Sentinel:
    def __init__(self, catalog: Catalog, context_budget_tokens: int = 6000, queue: ProposalQueue | None = None):
        self.catalog = catalog
        self.budget = context_budget_tokens
        self.queue = queue or ProposalQueue()

    # ------------------------------------------------------------------ detection

    def preflight(self, call: PreparedCall, tier: str | None) -> Detection | None:
        if call.prompt_tokens > self.budget:
            return Detection("context_overflow", [f"prompt is about {call.prompt_tokens} tokens, budget {self.budget}"],
                             healer_id_for("context_overflow", tier), stage="pre")
        return None

    def check(self, attempt: Attempt, call: PreparedCall, skill: Skill | None, skill_md: str | None = None) -> list[Detection]:
        tier = skill.tier if skill else None
        found: list[Detection] = []
        if attempt.error or not attempt.raw.strip():
            found.append(Detection("unclassified", [attempt.error or "the model returned an empty reply"], SELF_EXPANDING))
            return found
        if attempt.finish_reason in ("length", "max_tokens"):
            found.append(Detection("context_overflow", [f"generation stopped early (finish_reason={attempt.finish_reason})"],
                                   healer_id_for("context_overflow", tier)))
            return found
        out = attempt.output
        required = (skill.output_required if skill and skill.output_required else DEFAULT_REQUIRED)
        if out is None:
            found.append(Detection("format_loss", [attempt.parse_error or "output is not a JSON object"], healer_id_for("format_loss", tier)))
            return found
        missing = [k for k in required if k not in out]
        bad = []
        if "next_options" in out and (not isinstance(out["next_options"], list) or not out["next_options"]):
            bad.append("next_options is not a non-empty list")
        if isinstance(out.get("summary"), str) and len(out["summary"].split()) > 90:
            bad.append("summary is too long to read aloud")
        if missing or bad:
            found.append(Detection("format_loss", [f"missing keys: {', '.join(missing)}"] * bool(missing) + bad,
                                   healer_id_for("format_loss", tier)))
        text = f"{out.get('summary', '')}\n{out.get('response', '')}"
        req = token_set(call.request)
        if len(req) >= 3:
            covered = req & token_set(text)
            ratio = len(covered) / len(req)
            if ratio < 0.34:
                found.append(Detection("drift", [f"the reply covers {len(covered)} of {len(req)} key words in the request ({ratio:.0%})",
                                                 "missing: " + ", ".join(sorted(req - covered)[:8])], healer_id_for("drift", tier)))
        grounding = "\n".join([call.request, call.context, call.system, call.user])
        urls = [u.rstrip(".,") for u in _URL.findall(text) if u.rstrip(".,") not in grounding]
        figures = [f.strip() for f in _FIGURE.findall(text) if f.strip() not in grounding]
        evidence = [f"unsupported link: {u}" for u in urls[:5]]
        if len(figures) >= 2:
            evidence.append("unsupported figures: " + ", ".join(figures[:6]))
        if evidence:
            found.append(Detection("hallucination", evidence, healer_id_for("hallucination", tier)))
        return found

    # ------------------------------------------------------------------ healing

    def healer_info(self, healer_id: str) -> dict[str, Any]:
        s = self.catalog.by_id.get(healer_id)
        if not s:
            return {"id": healer_id, "name": healer_id, "available": False}
        return {"id": s.id, "name": s.name, "path": s.path, "description": s.description, "available": True}

    def repair(self, det: Detection, call: PreparedCall, attempt: Attempt | None) -> tuple[PreparedCall, str]:
        new = PreparedCall.from_dict(json.loads(json.dumps(call.to_dict())))
        if det.cls == "format_loss":
            new.json_mode = True
            new.repairs.append("Your previous reply was not the required JSON object (" + "; ".join(det.evidence) +
                               "). Reply again with ONLY the JSON object: summary, response, assumptions, next_options.")
            return new, "re-prompt with a strict output contract and JSON mode"
        if det.cls == "drift":
            cons = ("; ".join(call.constraints)) or "none stated"
            new.repairs.append(f"Your previous reply drifted from the request. Answer exactly this request: {call.request!r}. "
                               f"Respect these constraints: {cons}. Do not change the topic, scope or voice.")
            return new, "restate the request and constraints, then re-run"
        if det.cls == "hallucination":
            new.repairs.append("Your previous reply contained claims the input does not support (" + "; ".join(det.evidence) +
                               "). Remove them or list them under assumptions. Do not invent links, figures, quotes or sources.")
            return new, "re-run grounded in the input only"
        if det.cls == "context_overflow":
            budget_chars = max(800, self._budget_chars(new))
            if new.context and len(new.context) > budget_chars:
                new.user = new.user.replace(new.context, compress(new.context, budget_chars))
                new.context = compress(new.context, budget_chars)
            if new.prompt_tokens > self.budget:
                new.system = compress(new.system, max(1500, self.budget * 2))
            new.max_tokens = min(4000, int(new.max_tokens * 1.6))
            new.repairs.append("Keep the response under 300 words; summarise rather than repeat long inputs.")
            return new, "compress the context, raise the output budget and ask for a concise reply"
        new.repairs.append("The previous attempt failed (" + "; ".join(det.evidence) + "). Try again carefully.")
        return new, "retry once and queue the failure for the self-expanding healer"

    def _budget_chars(self, call: PreparedCall) -> int:
        fixed = len(call.system) + len(call.user) - len(call.context)
        return self.budget * 4 - fixed

    def proposal(self, det: Detection, skill: Skill | None) -> str:
        target = skill.path if skill else "(direct answer, no skill)"
        healer = self.healer_info(det.healer_id)
        return (f"Proposed for human review (never auto-applied): run {healer['name']} on {target} with its SkilLab-test "
                f"results. Evidence: {'; '.join(det.evidence)}. Suggested direction: {PLAYBOOK.get(det.cls, PLAYBOOK['unclassified'])}")

    def record(self, det: Detection, skill: Skill | None, strategy: str, attempt_no: int) -> HealRecord:
        queued = False
        if det.cls == "unclassified":
            self.queue.add(skill.id if skill else None, det.evidence)
            queued = True
        return HealRecord(det.cls, self.healer_info(det.healer_id), strategy, attempt_no, self.proposal(det, skill), queued)

    # ------------------------------------------------------------------ last-resort salvage

    def salvage(self, attempt: Attempt, dets: list[Detection], skill: Skill | None) -> tuple[dict[str, Any], list[str]]:
        notes: list[str] = []
        out = dict(attempt.output) if attempt.output else {}
        if not out:
            raw = attempt.raw.strip()
            if raw:
                first = re.split(r"(?<=[.!?])\s+", re.sub(r"[#*\x60>]", "", raw))[0]
                out = {"summary": truncate_words(first, 35), "response": raw, "assumptions": []}
                notes.append("The reply was not in the expected format, so it was wrapped as-is.")
            else:
                out = {"summary": "Sorry, I couldn't get a usable answer for that.", "response": attempt.error or "No output.",
                       "assumptions": []}
                notes.append("The model failed to answer.")
        for d in dets:
            if d.cls == "hallucination":
                for ev in d.evidence:
                    if ev.startswith("unsupported link: "):
                        u = ev.split(": ", 1)[1]
                        out["response"] = str(out.get("response", "")).replace(u, "[unverified link removed]")
                notes.append("Unsupported claims may remain; verify figures before relying on them.")
            if d.cls == "drift":
                notes.append("This answer may not match your request closely.")
            if d.cls == "context_overflow":
                notes.append("The answer may be cut short because the input was too long.")
        if not isinstance(out.get("next_options"), list) or not out.get("next_options"):
            out["next_options"] = list((skill.next_options if skill else []) or ["Rephrase the request.", "Try a different skill."])[:3]
        out.setdefault("assumptions", [])
        return out, notes


def compress(text: str, max_chars: int) -> str:
    """Keep the head and tail of a long text and mark the cut, so instructions at both ends survive."""
    if len(text) <= max_chars:
        return text
    head = int(max_chars * 0.6)
    tail = max_chars - head - 60
    return text[:head] + f"\n[... {len(text) - head - tail} characters trimmed by the Sentinel ...]\n" + text[-tail:]


class ProposalQueue:
    """The self-expanding healer's queue: unclassified failures, clustered by signature for human review."""

    def __init__(self, path: str | Path | None = None):
        self.path = Path(path) if path else None
        self.items: list[dict[str, Any]] = []
        if self.path and self.path.is_file():
            for line in self.path.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    self.items.append(json.loads(line))

    @staticmethod
    def signature(evidence: list[str]) -> str:
        key = " ".join(sorted(set(words(" ".join(evidence)))))[:200]
        return hashlib.sha1(key.encode("utf-8")).hexdigest()[:10]

    def add(self, skill_id: str | None, evidence: list[str]) -> dict[str, Any]:
        from .watching import scrub_for_log

        item = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S"), "skill_id": skill_id, "evidence": scrub_for_log(evidence),
                "signature": self.signature(evidence), "status": "queued"}
        self.items.append(item)
        if self.path:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(item) + "\n")
        return item

    def clusters(self, min_size: int = 2) -> list[dict[str, Any]]:
        groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for it in self.items:
            groups[it["signature"]].append(it)
        out = []
        for sig, items in sorted(groups.items(), key=lambda kv: -len(kv[1])):
            if len(items) < min_size:
                continue
            skills = sorted({i["skill_id"] or "direct" for i in items})
            out.append({"signature": sig, "count": len(items), "skills": skills, "example": items[0]["evidence"],
                        "draft": f"Draft healer 'unclassified-{sig}-healer': detect {items[0]['evidence'][0][:80]!r} "
                                 f"in {', '.join(skills)}; queued for human review (run {SELF_EXPANDING} to write it)."})
        return out
