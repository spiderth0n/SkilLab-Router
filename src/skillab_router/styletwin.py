"""Style-twin dashboard step (skeleton, on the SkilLab-Router-V1 branch).

Shows the style summary, the deciphered prompting level and the ranked candidate skills produced by
SkilLab-capture and SkilLab-modulator (root SkilLab, styletwin/), and lets the user confirm or edit
(accept or reject skills, edit traits) before a local draft package is requested from the hub.

The skeleton works on sample data and keeps the review state in memory. Key events go to the EXISTING local
audit log (auditlog.py), which honours SKILLAB_AUDIT_LOG=off.
"""

from __future__ import annotations

import copy
from typing import Any

from . import auditlog

STATUS = "skeleton, on SkilLab-Router-V1"
RUNTIME_POLICIES = ("off", "suggest-only", "apply-with-confirm", "auto-apply-in-scope")

SAMPLE_PROFILE: dict[str, Any] = {
    "profile_id": "sp-sample0001",
    "schema_version": "0.1.0",
    "runtime_policy": "suggest-only",
    "sources": ["hub-skills", "local-git", "router-conversations", "test-runs"],
    "traits": [
        {"kind": "naming", "value": "snake_case", "confidence": 0.86, "support": 4, "alternatives": {}},
        {"kind": "error_handling", "value": "exceptions-fail-fast", "confidence": 0.74, "support": 2, "alternatives": {}},
        {"kind": "commit_voice", "value": "imperative", "confidence": 0.8, "support": 2, "alternatives": {}},
        {"kind": "comments", "value": "inline-comments", "confidence": 0.45, "support": 1,
         "alternatives": {"few-comments": 0.4}},
        {"kind": "prompting", "value": "structured-with-constraints", "confidence": 0.8, "support": 2, "alternatives": {}},
    ],
    "conflicts": [
        {"kind": "comments", "values": ["inline-comments", "few-comments"], "sources": ["hub-skills", "supporting-tools"],
         "note": "signals disagree; ask the user which value to keep"},
    ],
}
SAMPLE_VECTOR: dict[str, Any] = {
    "scores": {"prompting": 1.0, "coding": 0.75, "writing": 0.5, "review": 0.5, "testing": 0.5, "architecture": 0.0},
    "confidence": {"prompting": 0.9, "coding": 0.9, "writing": 0.9, "review": 0.9, "testing": 0.9, "architecture": 0.9},
    "prompting_level": "advanced",
}
SAMPLE_CANDIDATES: list[dict[str, Any]] = [
    {"skill_id": "style-coder", "title": "Style Coder", "rationale": "coding habits observed", "score": 0.675,
     "accepted": None},
    {"skill_id": "style-reviewer", "title": "Style Reviewer", "rationale": "error-handling and test signals",
     "score": 0.5, "accepted": None},
    {"skill_id": "style-author", "title": "Style Author", "rationale": "writing and commit voice signals", "score": 0.5,
     "accepted": None},
    {"skill_id": "prompt-cleaner", "title": "Prompt Cleaner", "rationale": "prompting level is advanced", "score": 0.4,
     "accepted": None},
    {"skill_id": "style-tester", "title": "Style Tester", "rationale": "test style signals", "score": 0.45,
     "accepted": None},
]


def _audit(event: str, outcome: str, **details: Any) -> None:
    try:
        auditlog.record(event, source="style-twin", outcome=outcome, details=details)
    except Exception:  # noqa: BLE001 - logging never breaks the dashboard
        pass


class StyleTwinReview:
    """In-memory review state for the dashboard step. TODO: persist locally under ~/.skillab/styletwin."""

    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self.profile = copy.deepcopy(SAMPLE_PROFILE)
        self.vector = copy.deepcopy(SAMPLE_VECTOR)
        self.candidates = sorted(copy.deepcopy(SAMPLE_CANDIDATES), key=lambda c: (-c["score"], c["skill_id"]))
        self.review_status = "pending"   # pending | confirmed | edited

    # ------------------------------------------------------------------ read side
    def summary(self) -> str:
        return "; ".join(f"{t['kind']}: {t['value']} ({t['confidence']:.2f})" for t in self.profile["traits"])

    def dashboard(self) -> dict[str, Any]:
        return {
            "status": STATUS,
            "review_status": self.review_status,
            "style_summary": self.summary(),
            "prompting_level": self.vector["prompting_level"],
            "style_profile": self.profile,
            "proficiency_vector": self.vector,
            "ranked_skills": self.candidates,
            "conflicts": self.profile["conflicts"],
            "runtime_policies": list(RUNTIME_POLICIES),
            "next_options": self.next_options(),
        }

    def next_options(self) -> list[str]:
        if self.review_status == "pending":
            return ["accept or reject candidate skills", "edit a trait or resolve a conflict",
                    "confirm the profile as shown"]
        if any(c["accepted"] for c in self.candidates):
            return ["request a local draft package (nothing is published)", "change your selection"]
        return ["accept at least one candidate skill", "change your selection"]

    # ------------------------------------------------------------------ consent (recorded for capture)
    def consent(self, source_id: str, granted: bool, scope_size: int = 0) -> dict[str, Any]:
        event = "style_twin_consent_granted" if granted else "style_twin_consent_revoked"
        _audit(event, "granted" if granted else "revoked", source_id=source_id, scope_size=scope_size)
        return {"source_id": source_id, "consent": "granted" if granted else "revoked",
                "next_options": ["GET /v1/style-twin/dashboard", "opt in another source"]}

    # ------------------------------------------------------------------ review
    def review(self, accepted: list[str] | None = None, rejected: list[str] | None = None,
               trait_edits: dict[str, str] | None = None, runtime_policy: str | None = None,
               confirm: bool = False) -> dict[str, Any]:
        """Apply the user's choices. Unknown skill ids or policies raise ValueError."""
        accepted, rejected, trait_edits = accepted or [], rejected or [], trait_edits or {}
        ids = {c["skill_id"] for c in self.candidates}
        unknown = sorted((set(accepted) | set(rejected)) - ids)
        if unknown:
            raise ValueError(f"unknown candidate skill(s): {', '.join(unknown)}")
        if runtime_policy is not None and runtime_policy not in RUNTIME_POLICIES:
            raise ValueError(f"runtime_policy must be one of {', '.join(RUNTIME_POLICIES)}")
        kinds = {t["kind"]: t for t in self.profile["traits"]}
        bad = sorted(set(trait_edits) - set(kinds))
        if bad:
            raise ValueError(f"unknown trait(s): {', '.join(bad)}")
        for c in self.candidates:
            if c["skill_id"] in accepted:
                c["accepted"] = True
            if c["skill_id"] in rejected:
                c["accepted"] = False
        for kind, value in trait_edits.items():
            kinds[kind]["value"] = value
            kinds[kind]["confidence"] = 1.0   # the user set it
        if runtime_policy is not None:
            self.profile["runtime_policy"] = runtime_policy
        edited = bool(accepted or rejected or trait_edits or runtime_policy)
        if confirm or edited:
            self.review_status = "edited" if edited else "confirmed"
            _audit("style_twin_reviewed", self.review_status, profile_id=self.profile["profile_id"],
                   accepted=len([c for c in self.candidates if c["accepted"]]), trait_edits=len(trait_edits),
                   runtime_policy=self.profile["runtime_policy"])
        return self.dashboard()

    def package_request(self) -> dict[str, Any]:
        """Ask for a LOCAL draft package of the confirmed selection. Nothing is published or imported."""
        chosen = [c["skill_id"] for c in self.candidates if c["accepted"]]
        if self.review_status == "pending":
            return {"requested": False, "reason": "confirm or edit the profile first", "next_options": self.next_options()}
        if not chosen:
            return {"requested": False, "reason": "no candidate skill accepted", "next_options": self.next_options()}
        _audit("style_twin_package_requested", "requested", profile_id=self.profile["profile_id"], skills=len(chosen))
        return {
            "requested": True,
            "draft_only": True,
            "selected_skills": chosen,
            "style_profile": self.profile,
            "handoff": "SkilLab-hub: skillab-hub style-twin-draft (writes SKILL.md + skill.yaml to a local output dir)",
            "note": "Local draft only: nothing is published, no pull request is opened, nothing is imported into "
                    "SkilLab-SKILLS. Real packaging and release stay paused until the owner says otherwise.",
            "next_options": ["generate the draft with the hub", "lint the draft with skillab-test lint <draft dir>"],
        }


REVIEW = StyleTwinReview()
