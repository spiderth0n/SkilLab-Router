"""Stage 2 (Absorb — DRAFT): Proficiency scoring and gap to a complete skill combination.

STATUS: DRAFT — pending Satya's review of docs/PROFICIENCY-SCORING-SPEC.md on SkilLabV2.
This is the sale's front door: individual skills are public, while the paid product is the
complete, QG-100-verified skill combination that closes the user's proficiency gap.
"""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any

from ..catalog import Catalog

SPEC_STATUS = "DRAFT — pending Satya's review (see docs/PROFICIENCY-SCORING-SPEC.md)"

CAPABILITY_DIMENSIONS: tuple[str, ...] = (
    "prompting_clarity",
    "workflow_chaining",
    "domain_depth",
    "tooling_automation",
    "safety_privacy",
    "multilingual_ops",
)

BANDS: list[tuple[int, str]] = [
    (85, "expert"),
    (70, "advanced"),
    (50, "practitioner"),
    (30, "developing"),
    (0, "novice"),
]

_KNOWN_LANG_TOKENS = {
    "en": "en", "english": "en",
    "hi": "hi", "hindi": "hi",
    "es": "es", "spanish": "es",
    "ta": "ta", "tamil": "ta",
    "ar": "ar", "arabic": "ar",
    "bn": "bn", "bengali": "bn",
    "gu": "gu", "gujarati": "gu",
    "mr": "mr", "marathi": "mr",
    "hinglish": "hinglish",
}

_SAFETY_SENTINELS = ("pii-scrubber", "audit-log", "hallucination-guard")


def _band(score: int) -> str:
    for threshold, name in BANDS:
        if score >= threshold:
            return name
    return "novice"


def _extract_languages(profile: dict[str, Any], intake: dict[str, str]) -> list[str]:
    langs: list[str] = []
    for lang in (profile.get("languages_observed") or {}).keys():
        norm = _KNOWN_LANG_TOKENS.get(str(lang).strip().lower(), str(lang).strip().lower())
        if norm and norm not in langs:
            langs.append(norm)
    lang_text = intake.get("languages", "")
    for tok in re.findall(r"[A-Za-z]+", lang_text.lower()):
        norm = _KNOWN_LANG_TOKENS.get(tok)
        if norm and norm not in langs:
            langs.append(norm)
    return langs or ["en"]


def _assemble_target_combination(
    catalog: Catalog,
    goal: str,
    languages: list[str],
    max_skills: int = 8,
) -> list[dict[str, Any]]:
    """Use the Router catalog to assemble a complete, balanced skill combination for the stated goal."""
    hits = catalog.search(goal, limit=max_skills * 2) if goal.strip() else []
    selected: list[dict[str, Any]] = []
    seen: set[str] = set()

    for hit in hits:
        skill = hit.skill
        score = hit.score
        if skill.id in seen:
            continue
        selected.append({
            "id": skill.id,
            "name": skill.name,
            "tier": skill.tier,
            "category": skill.category,
            "relevance": round(float(score), 3),
            "role": "goal_core",
        })
        seen.add(skill.id)
        if len(selected) >= max(3, max_skills - len(_SAFETY_SENTINELS)):
            break

    for sid in _SAFETY_SENTINELS:
        if sid in seen:
            continue
        sk = catalog.get(sid)
        if sk is not None:
            selected.append({
                "id": sk.id,
                "name": sk.name,
                "tier": sk.tier,
                "category": sk.category,
                "relevance": 1.0,
                "role": "safety_sentinel",
            })
            seen.add(sk.id)

    non_en = [l for l in languages if l != "en"]
    if non_en and "polyglot" not in seen:
        sk = catalog.get("polyglot")
        if sk is not None:
            selected.append({
                "id": sk.id,
                "name": sk.name,
                "tier": sk.tier,
                "category": sk.category,
                "relevance": 1.0,
                "role": "language_bridge",
            })
            seen.add(sk.id)

    return selected[:max_skills]


def combination_hash(skills: list[str], languages: list[str]) -> str:
    payload = json.dumps({"skills": sorted(set(skills)), "languages": sorted(set(languages))}, sort_keys=True)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


def score_proficiency(
    usage_profile: dict[str, Any],
    *,
    goal: str | None = None,
    catalog: Catalog | None = None,
    max_skills: int = 8,
) -> dict[str, Any]:
    """Score current proficiency per capability area and compute the gap to a complete combination."""
    intake = dict(usage_profile.get("intake") or {})
    stated_goal = (goal or intake.get("target_goal") or intake.get("why_ai") or "").strip()
    if not stated_goal:
        raise ValueError("A stated goal is required (pass goal=... or complete Ved intake 'target_goal').")

    event_count = int(usage_profile.get("event_count", 0))
    days_observed = int(usage_profile.get("days_observed", 0))
    areas = dict(usage_profile.get("capability_areas") or {})
    chained_ratio = float(usage_profile.get("chained_event_ratio", 0.0))
    tool_ratio = float(usage_profile.get("tool_use_ratio", 0.0))
    sandbox_ratio = float(usage_profile.get("sandbox_use_ratio", 0.0))
    languages = _extract_languages(usage_profile, intake)

    intake_completeness = len([v for v in intake.values() if str(v).strip()]) / 5.0
    prompting_clarity = min(100, int(20 + intake_completeness * 40 + min(event_count, 20) * 2))
    workflow_chaining = min(100, int(10 + chained_ratio * 70 + min(days_observed, 14) * 1.5))
    domain_depth = min(100, int(15 + min(len(areas), 6) * 10 + min(event_count, 25) * 1.0))
    tooling_automation = min(100, int(10 + tool_ratio * 75 + (15 if "automat" in stated_goal.lower() else 0)))
    safety_privacy = min(100, int(20 + sandbox_ratio * 65 + (15 if usage_profile.get("pii_redactions_total", 0) >= 0 else 0)))
    multilingual_ops = min(100, int(40 + (35 if len(languages) > 1 else 25) + min(days_observed, 10) * 2))

    dimensions: dict[str, dict[str, Any]] = {
        "prompting_clarity": {
            "score": prompting_clarity,
            "band": _band(prompting_clarity),
            "evidence": f"{len(intake)}/5 intake answers, {event_count} recorded events",
        },
        "workflow_chaining": {
            "score": workflow_chaining,
            "band": _band(workflow_chaining),
            "evidence": f"chained_event_ratio={chained_ratio:.2f}, days_observed={days_observed}",
        },
        "domain_depth": {
            "score": domain_depth,
            "band": _band(domain_depth),
            "evidence": f"{len(areas)} capability area(s) observed",
        },
        "tooling_automation": {
            "score": tooling_automation,
            "band": _band(tooling_automation),
            "evidence": f"tool_use_ratio={tool_ratio:.2f}",
        },
        "safety_privacy": {
            "score": safety_privacy,
            "band": _band(safety_privacy),
            "evidence": f"sandbox_use_ratio={sandbox_ratio:.2f}",
        },
        "multilingual_ops": {
            "score": multilingual_ops,
            "band": _band(multilingual_ops),
            "evidence": f"languages={languages}",
        },
    }

    overall_score = round(sum(d["score"] for d in dimensions.values()) / len(dimensions))
    overall_band = _band(overall_score)

    cat = catalog if catalog is not None else Catalog.bundled()
    target_combination = _assemble_target_combination(cat, stated_goal, languages, max_skills=max_skills)
    target_skill_ids = [s["id"] for s in target_combination]

    weak_areas = [k for k, v in dimensions.items() if v["score"] < 70]
    gap_score = max(0, 100 - overall_score)
    combo_hash = combination_hash(target_skill_ids, languages)

    return {
        "spec_status": SPEC_STATUS,
        "study_id": usage_profile.get("study_id"),
        "stated_goal": stated_goal,
        "overall_score": overall_score,
        "overall_band": overall_band,
        "dimensions": dimensions,
        "gap": {
            "gap_score": gap_score,
            "weak_dimensions": weak_areas,
            "languages_needed": languages,
            "missing_skill_count": len(target_skill_ids),
            "summary": (
                f"Current model is incomplete ({overall_score}/100, {overall_band}). "
                f"Closing the {gap_score}-point gap requires a complete combination of "
                f"{len(target_skill_ids)} skills across {len(languages)} language(s)."
            ),
        },
        "target_combination": {
            "combination_hash": combo_hash,
            "skills": target_combination,
            "skill_ids": target_skill_ids,
            "languages": languages,
            "qg_required_chained": 100,
        },
        "summary": (
            f"[DRAFT] Proficiency {overall_score}/100 ({overall_band}); gap {gap_score}/100. "
            f"Recommended complete combination ({combo_hash}): {len(target_skill_ids)} skills, languages={languages}."
        ),
        "next_options": [
            "Size Firebox/Firecracker VMs for this combination (size_vms).",
            "Generate a paid quote for the complete combination (quote_combination).",
            "Review docs/PROFICIENCY-SCORING-SPEC.md to finalize scoring weights.",
        ],
    }
