"""Stage 1 (Identify): Consent-first study-period tracker and Ved conversational intake.

Records minimal, PII-scrubbed AI usage events over a user-chosen 7- or 14-day study period,
stored locally by default. Supports explicit opt-in, privacy notice acknowledgement,
pause, resume, stop, and permanent deletion at any time.
"""

from __future__ import annotations

import json
import re
import shutil
import uuid
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from ..pii_scrubber import scrub

ALLOWED_PERIOD_DAYS = (7, 14)

PRIVACY_NOTICE = (
    "SkilLab Discovery Study Privacy Notice: "
    "We record only minimal AI usage metadata (timestamp, capability area, language, "
    "workflow type, token/duration hints, and a PII-scrubbed summary of your prompt or intake answer). "
    "All personal data (emails, phones, cards, IDs, addresses, and any names you list) is scrubbed "
    "locally before storage. Data stays on this machine by default under ~/.skillab-router/discovery "
    "and is never sent to external servers. You may pause, stop, or permanently delete your study data at any time."
)

VED_INTAKE_QUESTIONS: list[dict[str, Any]] = [
    {
        "id": "why_ai",
        "prompt": "Why do you use AI today, and what outcome do you want it to deliver reliably?",
        "field": "primary_motivation",
    },
    {
        "id": "how_ai",
        "prompt": "How do you currently use AI in your day-to-day work (tools, prompting style, repetitive tasks)?",
        "field": "current_workflow",
    },
    {
        "id": "target_goal",
        "prompt": "What complete workflow or goal do you want your SkilLab delivery machine to handle end-to-end?",
        "field": "target_goal",
    },
    {
        "id": "languages",
        "prompt": "Which languages do you and your team work in (for example English, Hindi, Tamil, Bengali, Gujarati, Marathi)?",
        "field": "languages",
    },
    {
        "id": "study_period",
        "prompt": "Would you prefer a 7-day or 14-day study period so we can observe your real usage patterns?",
        "field": "preferred_period_days",
    },
]

_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,80}$")


def default_storage_dir() -> Path:
    return Path.home() / ".skillab-router" / "discovery"


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: datetime) -> str:
    return dt.replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _study_dir(study_id: str, storage_dir: str | Path | None = None) -> Path:
    if not _SAFE_ID_RE.match(study_id):
        raise ValueError(f"Invalid study_id {study_id!r}: use letters, digits, '.', '_' or '-' only.")
    root = Path(storage_dir) if storage_dir is not None else default_storage_dir()
    return root / study_id


def _load_meta(study_id: str, storage_dir: str | Path | None = None) -> tuple[Path, dict[str, Any]]:
    sdir = _study_dir(study_id, storage_dir)
    meta_path = sdir / "study.json"
    if not meta_path.exists():
        raise ValueError(f"Study {study_id!r} not found.")
    return sdir, json.loads(meta_path.read_text(encoding="utf-8"))


def _save_meta(sdir: Path, meta: dict[str, Any]) -> None:
    sdir.mkdir(parents=True, exist_ok=True)
    (sdir / "study.json").write_text(json.dumps(meta, indent=2, ensure_ascii=False), encoding="utf-8")


def _scrub_text(text: str, names: list[str] | None = None) -> tuple[str, int]:
    if not text:
        return "", 0
    res = scrub(text, names=names or None)
    out_text = str(res.get("clean_text", text))
    replaced = res.get("replaced") or []
    cnt = sum(int(item.get("times", 1)) for item in replaced if isinstance(item, dict))
    return out_text, cnt


def start_study(
    user_id: str,
    *,
    period_days: int = 7,
    consent_granted: bool = False,
    privacy_notice_ack: bool = False,
    storage_dir: str | Path | None = None,
    names_to_scrub: list[str] | None = None,
    study_id: str | None = None,
) -> dict[str, Any]:
    """Start a new consent-gated 7- or 14-day discovery study."""
    if not user_id or not user_id.strip():
        raise ValueError("user_id is required.")
    if period_days not in ALLOWED_PERIOD_DAYS:
        raise ValueError(f"period_days must be one of {ALLOWED_PERIOD_DAYS}, got {period_days!r}.")
    if not consent_granted or not privacy_notice_ack:
        return {
            "started": False,
            "status": "consent_required",
            "privacy_notice": PRIVACY_NOTICE,
            "summary": "Explicit opt-in consent and privacy notice acknowledgement are required before starting a study.",
            "next_options": [
                "Review the privacy notice and call start_study with consent_granted=True and privacy_notice_ack=True.",
                "Choose a 7-day or 14-day study period.",
            ],
        }

    sid = study_id or f"study-{uuid.uuid4().hex[:12]}"
    sdir = _study_dir(sid, storage_dir)
    if (sdir / "study.json").exists():
        raise ValueError(f"Study {sid!r} already exists.")

    now = _utc_now()
    ends = now + timedelta(days=period_days)
    scrubbed_user, _ = _scrub_text(user_id.strip(), names_to_scrub)
    meta = {
        "study_id": sid,
        "user_id": scrubbed_user,
        "status": "active",
        "period_days": period_days,
        "consent": {
            "granted": True,
            "privacy_notice_ack": True,
            "granted_at": _iso(now),
            "storage_mode": "local",
        },
        "names_to_scrub": list(names_to_scrub or []),
        "started_at": _iso(now),
        "ends_at": _iso(ends),
        "intake_answers": {},
        "event_count": 0,
    }
    _save_meta(sdir, meta)
    (sdir / "events.jsonl").write_text("", encoding="utf-8")

    first_q = VED_INTAKE_QUESTIONS[0]
    return {
        "started": True,
        "study_id": sid,
        "status": "active",
        "period_days": period_days,
        "ends_at": meta["ends_at"],
        "privacy_notice": PRIVACY_NOTICE,
        "storage_path": str(sdir),
        "next_intake_question": first_q,
        "summary": f"Started {period_days}-day local discovery study {sid}. First Ved intake question is ready.",
        "next_options": [
            f"Answer Ved intake question '{first_q['id']}': {first_q['prompt']}",
            "Record AI usage events as you work.",
            "Pause, stop, or delete the study at any time.",
        ],
    }


def intake_next_question(study_id: str, *, storage_dir: str | Path | None = None) -> dict[str, Any]:
    """Return the next unanswered Ved conversational intake question."""
    _, meta = _load_meta(study_id, storage_dir)
    answered = meta.get("intake_answers", {})
    for q in VED_INTAKE_QUESTIONS:
        if q["id"] not in answered:
            return {
                "study_id": study_id,
                "completed": False,
                "answered_count": len(answered),
                "total_questions": len(VED_INTAKE_QUESTIONS),
                "question": q,
                "summary": f"Ved intake ({len(answered)}/{len(VED_INTAKE_QUESTIONS)}): {q['prompt']}",
                "next_options": [
                    f"Submit answer for '{q['id']}' via record_intake_answer.",
                    "Pause or stop the study anytime.",
                ],
            }
    return {
        "study_id": study_id,
        "completed": True,
        "answered_count": len(answered),
        "total_questions": len(VED_INTAKE_QUESTIONS),
        "question": None,
        "summary": "Ved conversational intake is complete. Usage events continue to build your study profile.",
        "next_options": [
            "Build your usage profile (build_usage_profile).",
            "Run draft proficiency scoring to see your gap to a complete skill combination.",
        ],
    }


def record_intake_answer(
    study_id: str,
    question_id: str,
    answer: str,
    *,
    storage_dir: str | Path | None = None,
) -> dict[str, Any]:
    """Record a PII-scrubbed answer to a Ved conversational intake question."""
    sdir, meta = _load_meta(study_id, storage_dir)
    if meta["status"] != "active":
        raise ValueError(f"Study {study_id!r} is {meta['status']!r}; resume it before recording intake answers.")
    valid_ids = {q["id"] for q in VED_INTAKE_QUESTIONS}
    if question_id not in valid_ids:
        raise ValueError(f"Unknown intake question_id {question_id!r}. Valid: {sorted(valid_ids)}")
    if not answer or not answer.strip():
        raise ValueError("answer must be non-empty.")

    scrubbed, redactions = _scrub_text(answer.strip()[:1000], meta.get("names_to_scrub"))
    meta.setdefault("intake_answers", {})[question_id] = {
        "answer": scrubbed,
        "redactions": redactions,
        "recorded_at": _iso(_utc_now()),
    }
    _save_meta(sdir, meta)

    nxt = intake_next_question(study_id, storage_dir=storage_dir)
    return {
        "study_id": study_id,
        "question_id": question_id,
        "scrubbed_answer": scrubbed,
        "pii_redactions": redactions,
        "intake_completed": nxt["completed"],
        "next_question": nxt["question"],
        "summary": (
            f"Recorded scrubbed answer for '{question_id}' ({redactions} PII item(s) masked). "
            + nxt["summary"]
        ),
        "next_options": nxt["next_options"],
    }


def record_event(
    study_id: str,
    *,
    prompt_summary: str,
    capability_area: str = "general",
    language: str = "en",
    workflow_type: str = "single_prompt",
    chained_steps: int = 1,
    used_tools: bool = False,
    used_sandbox: bool = False,
    token_estimate: int = 0,
    timestamp: str | None = None,
    storage_dir: str | Path | None = None,
) -> dict[str, Any]:
    """Record a single minimal, PII-scrubbed AI usage event while study is active."""
    sdir, meta = _load_meta(study_id, storage_dir)
    if meta["status"] != "active":
        return {
            "recorded": False,
            "study_id": study_id,
            "status": meta["status"],
            "summary": f"Event not recorded because study {study_id!r} is {meta['status']!r}.",
            "next_options": [
                "Resume the study to continue recording." if meta["status"] == "paused" else "Start a new study.",
                "Build usage profile from existing events.",
            ],
        }

    scrubbed_summary, redactions = _scrub_text((prompt_summary or "").strip()[:400], meta.get("names_to_scrub"))
    ts = timestamp or _iso(_utc_now())
    event = {
        "timestamp": ts,
        "capability_area": (capability_area or "general").strip().lower(),
        "language": (language or "en").strip().lower(),
        "workflow_type": (workflow_type or "single_prompt").strip().lower(),
        "chained_steps": max(1, int(chained_steps)),
        "used_tools": bool(used_tools),
        "used_sandbox": bool(used_sandbox),
        "token_estimate": max(0, int(token_estimate)),
        "prompt_summary": scrubbed_summary,
        "pii_redactions": redactions,
    }
    with (sdir / "events.jsonl").open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(event, ensure_ascii=False) + "\n")

    meta["event_count"] = int(meta.get("event_count", 0)) + 1
    _save_meta(sdir, meta)

    return {
        "recorded": True,
        "study_id": study_id,
        "event_count": meta["event_count"],
        "pii_redactions": redactions,
        "summary": f"Recorded minimal event #{meta['event_count']} ({event['capability_area']}, {event['language']}); {redactions} PII item(s) masked.",
        "next_options": [
            "Continue recording events over the study period.",
            "Build usage profile when ready to score proficiency.",
            "Pause, stop, or delete the study anytime.",
        ],
    }


def _set_status(study_id: str, new_status: str, storage_dir: str | Path | None = None) -> dict[str, Any]:
    sdir, meta = _load_meta(study_id, storage_dir)
    if meta["status"] == "stopped" and new_status == "active":
        raise ValueError(f"Study {study_id!r} is stopped and cannot be resumed; start a new study instead.")
    meta["status"] = new_status
    meta[f"{new_status}_at"] = _iso(_utc_now())
    _save_meta(sdir, meta)
    return {
        "study_id": study_id,
        "status": new_status,
        "summary": f"Study {study_id!r} is now {new_status}.",
        "next_options": [
            "Build usage profile from recorded events.",
            "Delete study data permanently if you no longer want it kept locally.",
        ],
    }


def pause_study(study_id: str, *, storage_dir: str | Path | None = None) -> dict[str, Any]:
    return _set_status(study_id, "paused", storage_dir)


def resume_study(study_id: str, *, storage_dir: str | Path | None = None) -> dict[str, Any]:
    return _set_status(study_id, "active", storage_dir)


def stop_study(study_id: str, *, storage_dir: str | Path | None = None) -> dict[str, Any]:
    return _set_status(study_id, "stopped", storage_dir)


def delete_study(study_id: str, *, storage_dir: str | Path | None = None) -> dict[str, Any]:
    """Permanently delete all local files for a discovery study."""
    sdir = _study_dir(study_id, storage_dir)
    if not sdir.exists():
        raise ValueError(f"Study {study_id!r} not found.")
    shutil.rmtree(sdir)
    return {
        "deleted": True,
        "study_id": study_id,
        "summary": f"Permanently deleted all local discovery data for study {study_id!r}.",
        "next_options": ["Start a new discovery study if needed."],
    }


def build_usage_profile(study_id: str, *, storage_dir: str | Path | None = None) -> dict[str, Any]:
    """Aggregate scrubbed events and Ved intake answers into a structured UsageProfile."""
    sdir, meta = _load_meta(study_id, storage_dir)
    events_path = sdir / "events.jsonl"
    events: list[dict[str, Any]] = []
    if events_path.exists():
        for line in events_path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line:
                events.append(json.loads(line))

    days_observed: set[str] = set()
    areas: Counter[str] = Counter()
    languages: Counter[str] = Counter()
    workflows: Counter[str] = Counter()
    chained_events = 0
    tool_events = 0
    sandbox_events = 0
    total_tokens = 0
    total_redactions = 0

    for ev in events:
        ts = str(ev.get("timestamp", ""))
        if len(ts) >= 10:
            days_observed.add(ts[:10])
        areas[str(ev.get("capability_area", "general"))] += 1
        languages[str(ev.get("language", "en"))] += 1
        workflows[str(ev.get("workflow_type", "single_prompt"))] += 1
        if int(ev.get("chained_steps", 1)) > 1:
            chained_events += 1
        if ev.get("used_tools"):
            tool_events += 1
        if ev.get("used_sandbox"):
            sandbox_events += 1
        total_tokens += int(ev.get("token_estimate", 0))
        total_redactions += int(ev.get("pii_redactions", 0))

    intake = {k: v.get("answer", "") for k, v in (meta.get("intake_answers") or {}).items()}
    return {
        "study_id": study_id,
        "user_id": meta["user_id"],
        "status": meta["status"],
        "period_days": meta["period_days"],
        "started_at": meta["started_at"],
        "ends_at": meta["ends_at"],
        "days_observed": len(days_observed),
        "event_count": len(events),
        "capability_areas": dict(areas.most_common()),
        "languages_observed": dict(languages.most_common()),
        "workflow_types": dict(workflows.most_common()),
        "chained_event_ratio": round(chained_events / len(events), 3) if events else 0.0,
        "tool_use_ratio": round(tool_events / len(events), 3) if events else 0.0,
        "sandbox_use_ratio": round(sandbox_events / len(events), 3) if events else 0.0,
        "total_token_estimate": total_tokens,
        "pii_redactions_total": total_redactions,
        "intake": intake,
        "summary": (
            f"Usage profile for {study_id}: {len(events)} event(s) across {len(days_observed)} active day(s), "
            f"{len(languages)} language(s), {len(areas)} capability area(s)."
        ),
        "next_options": [
            "Run draft proficiency scoring (score_proficiency) to measure your current level and gap.",
            "Continue recording events if the study period is still active.",
            "Delete local study data anytime with delete_study.",
        ],
    }
