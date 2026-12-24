"""Style-twin dashboard step (skeleton, on the SkilLab-Router-V1 branch).

Shows the style summary, the deciphered prompting level and the ranked candidate skills produced by
SkilLab-capture and SkilLab-modulator (root SkilLab, styletwin/), and lets the user confirm or edit
(accept or reject skills, edit traits) before a local draft package is requested from the hub.

The dashboard shows a real modulator output once one is loaded (HTTP body, CLI --profile FILE, MCP profile
argument) and falls back to the built-in sample profile only while none is loaded; profile_source says which.
Review state is saved as JSON (atomic write, redacted like the audit log) under ~/.skillab/styletwin/review.json
(override: SKILLAB_STYLETWIN_STATE, or <SKILLAB_STYLETWIN_HOME>/review.json) and loaded again at startup, so
edits survive a restart; reset clears it. Key events go to the EXISTING local audit log (auditlog.py), which
honours SKILLAB_AUDIT_LOG=off.
"""

from __future__ import annotations

import copy
import json
import os
import tempfile
import threading
from pathlib import Path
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
# Real SkilLab-SKILLS library ids that the root modulator proposes for the sample profile's traits
# (naming, error handling, commit voice, comments, prompting). No placeholder names.
SAMPLE_CANDIDATES: list[dict[str, Any]] = [
    {"skill_id": "prompt-harness-architect", "title": "Prompt Harness Architect",
     "rationale": "matches your style signals: llm, prompt (prompting)", "score": 1.0, "accepted": None},
    {"skill_id": "debugging-and-error-recovery", "title": "Debugging And Error Recovery",
     "rationale": "matches your style signals: debugging, error (error handling)", "score": 1.0, "accepted": None},
    {"skill_id": "commit-craft", "title": "Commit Craft",
     "rationale": "matches your style signals: commit (commit voice)", "score": 1.0, "accepted": None},
    {"skill_id": "tidy-comments", "title": "Tidy Comments",
     "rationale": "matches your style signals: comment, improve (comments)", "score": 1.0, "accepted": None},
    {"skill_id": "namekit", "title": "Namekit",
     "rationale": "matches your style signals: naming (naming)", "score": 1.0, "accepted": None},
]


TRAIT_KINDS = ("naming", "comments", "commit_voice", "error_handling", "abstractions", "formatting", "test_style",
               "prompting")
MAX_KEYWORDS = 40
DIMENSIONS = ("prompting", "coding", "writing", "review", "testing", "architecture")
PROMPTING_LEVELS = ("beginner", "intermediate", "advanced")
MAX_LABEL = 200          # trait values and labels are short derived labels, never captured text
STATE_VERSION = 1


def state_path() -> Path:
    """Where the review state is saved: $SKILLAB_STYLETWIN_STATE, else <style-twin home>/review.json."""
    env = os.environ.get("SKILLAB_STYLETWIN_STATE")
    if env:
        return Path(env).expanduser()
    home = os.environ.get("SKILLAB_STYLETWIN_HOME")
    base = Path(home).expanduser() if home else Path.home() / ".skillab" / "styletwin"
    return base / "review.json"


def _num01(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and 0 <= v <= 1


def _label(v: Any, limit: int = MAX_LABEL) -> bool:
    return isinstance(v, str) and 0 < len(v) <= limit


def validate_profile(data: Any) -> dict[str, Any]:
    """Check a modulator output (style_profile, proficiency_vector, candidates) against the style-twin schemas.

    Returns a normalised copy {style_profile, proficiency_vector, candidates, consent_ids}. Raises ValueError
    with a short reason when anything is malformed.
    """
    if not isinstance(data, dict):
        raise ValueError("profile must be a JSON object (the output of python -m styletwin modulate)")
    prof, vec = data.get("style_profile"), data.get("proficiency_vector")
    cands = data.get("candidates", data.get("ranked_skills"))
    if not isinstance(prof, dict):
        raise ValueError("missing object 'style_profile'")
    if not isinstance(vec, dict):
        raise ValueError("missing object 'proficiency_vector'")
    # An empty list is valid: the modulator proposes no candidates when no library skill matches the profile.
    if not isinstance(cands, list):
        raise ValueError("missing list 'candidates'")

    if not _label(prof.get("profile_id"), 100):
        raise ValueError("style_profile.profile_id must be a non-empty string")
    if not isinstance(prof.get("schema_version"), str):
        raise ValueError("style_profile.schema_version must be a string")
    policy = prof.get("runtime_policy", "suggest-only")
    if policy not in RUNTIME_POLICIES:
        raise ValueError(f"style_profile.runtime_policy must be one of {', '.join(RUNTIME_POLICIES)}")
    sources = prof.get("sources", [])
    if not isinstance(sources, list) or not all(isinstance(x, str) for x in sources):
        raise ValueError("style_profile.sources must be a list of strings")
    traits = prof.get("traits")
    if not isinstance(traits, list):
        raise ValueError("style_profile.traits must be a list")
    kinds: set[str] = set()
    for i, t in enumerate(traits):
        if not isinstance(t, dict) or t.get("kind") not in TRAIT_KINDS:
            raise ValueError(f"style_profile.traits[{i}].kind must be one of {', '.join(TRAIT_KINDS)}")
        if t["kind"] in kinds:
            raise ValueError(f"style_profile.traits[{i}]: duplicate trait {t['kind']!r}")
        kinds.add(t["kind"])
        if not _label(t.get("value")):
            raise ValueError(f"style_profile.traits[{i}].value must be a short non-empty string")
        if not _num01(t.get("confidence")):
            raise ValueError(f"style_profile.traits[{i}].confidence must be a number from 0 to 1")
        if "support" in t and not (isinstance(t["support"], int) and not isinstance(t["support"], bool)
                                   and t["support"] >= 0):
            raise ValueError(f"style_profile.traits[{i}].support must be a non-negative integer")
        alts = t.get("alternatives", {})
        if not isinstance(alts, dict) or not all(isinstance(k, str) and _num01(v) for k, v in alts.items()):
            raise ValueError(f"style_profile.traits[{i}].alternatives must map labels to numbers from 0 to 1")
    conflicts = prof.get("conflicts", [])
    if not isinstance(conflicts, list):
        raise ValueError("style_profile.conflicts must be a list")
    for i, c in enumerate(conflicts):
        if not isinstance(c, dict) or not isinstance(c.get("kind"), str):
            raise ValueError(f"style_profile.conflicts[{i}] must be an object with 'kind'")
        vals = c.get("values")
        if not isinstance(vals, list) or len(vals) < 2 or not all(isinstance(v, str) for v in vals):
            raise ValueError(f"style_profile.conflicts[{i}].values must list at least two labels")
        if not isinstance(c.get("sources", []), list):
            raise ValueError(f"style_profile.conflicts[{i}].sources must be a list")

    for key in ("scores", "confidence"):
        dims = vec.get(key)
        if not isinstance(dims, dict) or set(dims) != set(DIMENSIONS) or not all(_num01(v) for v in dims.values()):
            raise ValueError(f"proficiency_vector.{key} must score {', '.join(DIMENSIONS)} from 0 to 1")
    if vec.get("prompting_level") not in PROMPTING_LEVELS:
        raise ValueError(f"proficiency_vector.prompting_level must be one of {', '.join(PROMPTING_LEVELS)}")

    ids: set[str] = set()
    for i, c in enumerate(cands):
        if not isinstance(c, dict) or not _label(c.get("skill_id"), 100):
            raise ValueError(f"candidates[{i}].skill_id must be a non-empty string")
        if c["skill_id"] in ids:
            raise ValueError(f"candidates[{i}]: duplicate skill_id {c['skill_id']!r}")
        ids.add(c["skill_id"])
        if "score" in c and not _num01(c["score"]):
            raise ValueError(f"candidates[{i}].score must be a number from 0 to 1")
        for key in ("title", "rationale"):
            if key in c and not isinstance(c[key], str):
                raise ValueError(f"candidates[{i}].{key} must be a string")
        if c.get("accepted") not in (None, True, False):
            raise ValueError(f"candidates[{i}].accepted must be true, false or null")

    consent_ids = data.get("consent_ids") or prof.get("consent_ids") or []
    if not isinstance(consent_ids, list) or not all(_label(x, 64) for x in consent_ids):
        raise ValueError("consent_ids must be a list of consent id strings")

    keywords = data.get("personal_keywords") or []
    if not isinstance(keywords, list) or len(keywords) > MAX_KEYWORDS or not all(_label(x) for x in keywords):
        raise ValueError(f"personal_keywords must be a list of up to {MAX_KEYWORDS} short strings")

    profile = copy.deepcopy(prof)
    profile.setdefault("runtime_policy", "suggest-only")
    profile.setdefault("sources", [])
    profile.setdefault("conflicts", [])
    profile.pop("consent_ids", None)
    for t in profile["traits"]:
        t.setdefault("support", 0)
        t.setdefault("alternatives", {})
    out_c = []
    for c in cands:
        c = copy.deepcopy(c)
        c.setdefault("title", c["skill_id"])
        c.setdefault("rationale", "")
        c.setdefault("score", 0.0)
        c["accepted"] = None          # a fresh profile starts unreviewed
        out_c.append(c)
    return {"style_profile": profile, "proficiency_vector": copy.deepcopy(vec), "candidates": out_c,
            "consent_ids": sorted(set(consent_ids)), "personal_keywords": list(keywords)}


def _audit(event: str, outcome: str, **details: Any) -> None:
    try:
        auditlog.record(event, source="style-twin", outcome=outcome, details=details)
    except Exception:  # noqa: BLE001 - logging never breaks the dashboard
        pass


class StyleTwinReview:
    """Review state for the dashboard step, saved to a local JSON file so it survives a restart."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._stamp: tuple[str, float, int] | None = None
        self._use_sample()
        self._load()

    def _use_sample(self) -> None:
        self.profile = copy.deepcopy(SAMPLE_PROFILE)
        self.vector = copy.deepcopy(SAMPLE_VECTOR)
        self.candidates = sorted(copy.deepcopy(SAMPLE_CANDIDATES), key=lambda c: (-c["score"], c["skill_id"]))
        self.review_status = "pending"   # pending | confirmed | edited
        self.profile_source = "sample"   # sample | loaded
        self.consent_ids: list[str] = []
        self.keywords: list[str] = []    # the user's own words, for Skimmer (an interview fills them in)

    # ------------------------------------------------------------------ saved state
    @staticmethod
    def _file_stamp(path: Path) -> tuple[str, float, int] | None:
        try:
            st = path.stat()
        except OSError:
            return None
        return (str(path), st.st_mtime, st.st_size)

    def _apply_state(self, data: dict[str, Any]) -> bool:
        try:
            if data.get("profile_source") == "loaded":
                norm = validate_profile(data)
                self.profile, self.vector = norm["style_profile"], norm["proficiency_vector"]
                self.candidates = norm["candidates"]
                self.consent_ids = norm["consent_ids"]
                self.keywords = norm["personal_keywords"]
                self.profile_source = "loaded"
            else:
                self._use_sample()
                for key in ("profile", "vector", "candidates"):
                    src = {"profile": "style_profile", "vector": "proficiency_vector", "candidates": "candidates"}[key]
                    if isinstance(data.get(src), (dict, list)):
                        setattr(self, key, data[src])
            saved = {c["skill_id"]: c.get("accepted") for c in data.get("candidates", []) if isinstance(c, dict)}
            for c in self.candidates:
                if c["skill_id"] in saved and saved[c["skill_id"]] in (True, False, None):
                    c["accepted"] = saved[c["skill_id"]]
            if data.get("review_status") in ("pending", "confirmed", "edited"):
                self.review_status = data["review_status"]
            return True
        except (ValueError, KeyError, TypeError, AttributeError):
            return False

    def _load(self) -> None:
        path = state_path()
        stamp = self._file_stamp(path)
        self._stamp = stamp
        if stamp is None:
            return
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if not isinstance(data, dict) or not self._apply_state(data):
            self._use_sample()

    def _sync(self) -> None:
        """Pick up changes another process made to the saved state (for example a revoke that purged it)."""
        path = state_path()
        stamp = self._file_stamp(path)
        if stamp == self._stamp:
            return
        if stamp is None:
            self._use_sample()
            self._stamp = None
            return
        self._load()

    def _save(self) -> None:
        path = state_path()
        data = auditlog.redact({
            "version": STATE_VERSION,
            "profile_source": self.profile_source,
            "consent_ids": self.consent_ids,
            "personal_keywords": self.keywords,
            "review_status": self.review_status,
            "style_profile": self.profile,
            "proficiency_vector": self.vector,
            "candidates": self.candidates,
        })
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".review-", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(data, fh, indent=2, ensure_ascii=False)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
        self._stamp = self._file_stamp(path)

    def reset(self) -> None:
        """Back to the built-in sample, unreviewed, and delete the saved state."""
        with self._lock:
            self._use_sample()
            try:
                state_path().unlink()
            except FileNotFoundError:
                pass
            self._stamp = None

    # ------------------------------------------------------------------ load a real profile
    def load_profile(self, data: Any) -> dict[str, Any]:
        """Replace the sample with a validated modulator output and save it. Malformed input raises ValueError."""
        norm = validate_profile(data)
        with self._lock:
            self.profile = norm["style_profile"]
            self.vector = norm["proficiency_vector"]
            self.candidates = sorted(norm["candidates"], key=lambda c: (-c["score"], c["skill_id"]))
            self.consent_ids = norm["consent_ids"]
            self.keywords = norm["personal_keywords"]
            self.profile_source = "loaded"
            self.review_status = "pending"
            self._save()
        _audit("style_twin_profile_generated", "loaded", step="dashboard_load", profile_id=self.profile["profile_id"],
               traits=len(self.profile["traits"]), candidates=len(self.candidates), consent_ids=len(self.consent_ids))
        return self.dashboard()

    # ------------------------------------------------------------------ read side
    def summary(self) -> str:
        return "; ".join(f"{t['kind']}: {t['value']} ({t['confidence']:.2f})" for t in self.profile["traits"])

    def dashboard(self) -> dict[str, Any]:
        with self._lock:
            self._sync()
            return self._dashboard()

    def _dashboard(self) -> dict[str, Any]:
        loaded = self.profile_source == "loaded"
        return {
            "status": STATUS,
            "review_status": self.review_status,
            "profile_source": self.profile_source,
            "profile_id": self.profile["profile_id"],
            "profile_note": (f"loaded modulator profile {self.profile['profile_id']}" if loaded else
                             "built-in sample profile (no modulator profile loaded yet)"),
            "style_summary": self.summary(),
            "prompting_level": self.vector["prompting_level"],
            "style_profile": self.profile,
            "proficiency_vector": self.vector,
            "ranked_skills": self.candidates,
            "conflicts": self.profile["conflicts"],
            "personal_keywords": self.keywords,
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
        with self._lock:
            self._sync()
            return self._review(accepted, rejected, trait_edits, runtime_policy, confirm)

    def _review(self, accepted: list[str] | None = None, rejected: list[str] | None = None,
                trait_edits: dict[str, str] | None = None, runtime_policy: str | None = None,
                confirm: bool = False) -> dict[str, Any]:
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
            self._save()
        return self._dashboard()

    def package_request(self, delay_ms: float | None = None, add_skills: list[str] | None = None,
                        balance: dict[str, Any] | None = None, catalog: Any = None) -> dict[str, Any]:
        """Ask for a LOCAL draft package of the confirmed selection. Nothing is published or imported.

        Two checks always run and cannot be switched off: Balance judges the tier mix, and P-Delay needs a delay value.
        `balance` holds Balance settings for this package only."""
        with self._lock:
            self._sync()
            return self._package_request(delay_ms, add_skills, balance, catalog)

    def _package_request(self, delay_ms: float | None, add_skills: list[str] | None, balance: dict[str, Any] | None,
                         catalog: Any) -> dict[str, Any]:
        chosen = [c["skill_id"] for c in self.candidates if c["accepted"]]
        if self.review_status == "pending":
            return {"requested": False, "reason": "confirm or edit the profile first", "next_options": self.next_options()}
        if not chosen:
            return {"requested": False, "reason": "no candidate skill accepted", "next_options": self.next_options()}
        from . import pdelay
        from .balancing import check
        from .catalog import Catalog, CatalogError

        catalog = catalog or Catalog.bundled()
        chosen = list(dict.fromkeys([*chosen, *(add_skills or [])]))
        twin = {"style_profile": self.profile, "proficiency_vector": self.vector}
        problems, fixes, mix, delay = [], [], None, {}
        try:
            mix = check(catalog, chosen, profile=twin, overrides=balance)
            if mix["verdict"] == "refuse":
                problems.append(mix["summary"])
                fixes.append("fix the mix: reject some accepted skills or add others with add_skills")
        except (CatalogError, ValueError) as exc:
            problems.append(f"Balance could not judge the mix: {exc}")
            fixes.append("correct the skill ids or the Balance settings")
        try:
            delay = pdelay.package_delay(delay_ms, twin)
        except ValueError as exc:
            problems.append(f"P-Delay: {exc}")
            fixes.append("set a delay, for example delay_ms 800")
        if problems:
            _audit("style_twin_package_requested", "refused", profile_id=self.profile["profile_id"], skills=len(chosen),
                   balance=(mix or {}).get("verdict"), delay_set=bool(delay))
            return {"requested": False, "reason": " ".join(p.rstrip(".") + "." for p in problems), "balance": mix,
                    "delay_ms": delay.get("delay_ms"), "next_options": fixes}
        _audit("style_twin_package_requested", "requested", profile_id=self.profile["profile_id"], skills=len(chosen),
               balance=mix["verdict"], delay_ms=delay["delay_ms"])
        return {
            "requested": True,
            "draft_only": True,
            "profile_source": self.profile_source,
            "profile_id": self.profile["profile_id"],
            "selected_skills": chosen,
            "skill_tiers": {i: catalog.get(i).tier for i in chosen},
            "delay_ms": delay["delay_ms"],
            "delay_source": delay["source"],
            "balance": mix,
            "balance_overrides": balance or {},
            "style_profile": self.profile,
            "proficiency_vector": self.vector,
            "handoff": "SkilLab-hub: skillab-hub style-twin-draft (writes SKILL.md + skill.yaml to a local output dir)",
            "note": "Local draft only: nothing is published, no pull request is opened, nothing is imported into "
                    "SkilLab-SKILLS. Real packaging and release stay paused until the owner says otherwise.",
            "next_options": ["generate the draft with the hub", "lint the draft with skillab-test lint <draft dir>"],
        }


REVIEW = StyleTwinReview()
