"""MCP server for SkilLab-Router: stdio (newline-delimited JSON-RPC 2.0) and the HTTP /mcp endpoint in api.py.

The tool surface follows the MCP-driven tool interface of Anil-matcha/Open-Generative-AI (MIT): every core
action is one MCP tool with a JSON schema, so any MCP client (Ved, Claude Desktop, IDE agents) can drive it.

    skillab-router-mcp                      # stdio
    skillab-router mcp --once route_request '{"request": "write a cold email"}'
"""

from __future__ import annotations

import json
import sys
from typing import Any, TextIO

from . import __version__

PROTOCOLS = ("2025-06-18", "2025-03-26", "2024-11-05")


def _obj(props: dict[str, Any], required: list[str] | None = None) -> dict[str, Any]:
    return {"type": "object", "properties": props, "required": required or []}


S = {"type": "string"}
TOOLS: list[dict[str, Any]] = [
    {"name": "route_request", "description": "Route a natural-language request to the best SkilLab skill, run it, check it with the Sentinel healers and return the result with a speech-ready line and next options.",
     "inputSchema": _obj({"request": S, "session_id": S, "context": S, "skill": {**S, "description": "Force a skill id"},
                          "constraints": {"type": "array", "items": S}, "inputs": {"type": "object"},
                          "clarify": {"type": "boolean", "description": "Ask when two skills tie (default true)"},
                          "runtime": {**S, "description": "Sandbox the skill call: firecracker (Linux+KVM) or fake"},
                          "delay_ms": {"type": "number", "description": "P-Delay: per-request delay in ms before the skill runs"},
                          "skim": {"type": "boolean", "description": "Skimmer: skim the prompt to the user's keywords before the skill runs"},
                          "pdelay": {"type": "boolean", "description": "P-Delay: turn the delay on or off for this request"},
                          "chain": {"type": "boolean", "description": "Run Skimmer then P-Delay before the skill runs"},
                          "guard": {"type": "boolean", "description": "Hallucination Guard: check the finished output against local facts"},
                          "polyglot": {"type": "boolean", "description": "Polyglot: work on a standardized English prompt and reply in the user's language"},
                          "language_engine": {"type": "boolean", "description": "Language Engine: work in the user's own language, without English in between"},
                          "polyglot_chain": {"type": "boolean", "description": "Run Polyglot, then Skimmer, then P-Delay"},
                          "language": {**S, "description": "Polyglot: the request's language (code or name) instead of detection"},
                          "balance": {"type": "boolean", "description": "Balance: judge this skill with the session's recent ones before it runs"}}, ["request"])},
    {"name": "ved_ask", "description": "Voice-first variant of route_request for Ved: returns SAY (speech-ready), DETAILS and OPTIONS as plain text. Answers a pending question when the session has one.",
     "inputSchema": _obj({"text": S, "session_id": S}, ["text"])},
    {"name": "resume_session", "description": "Answer the router's pending question (for example which skill to use) and continue.",
     "inputSchema": _obj({"session_id": S, "answer": S}, ["session_id", "answer"])},
    {"name": "classify_intent", "description": "Classify a request: intent kind, tier, confidence and the skill shortlist. Runs nothing.",
     "inputSchema": _obj({"request": S}, ["request"])},
    {"name": "search_skills", "description": "Ranked search over the SkilLab-SKILLS catalog.",
     "inputSchema": _obj({"query": S, "limit": {"type": "integer"}, "tier": S}, ["query"])},
    {"name": "list_skills", "description": "List skills, optionally by tier (handy, coding, architecture, sentinel) and category.",
     "inputSchema": _obj({"tier": S, "category": S})},
    {"name": "get_skill", "description": "One skill's definition and, when available, its SKILL.md.",
     "inputSchema": _obj({"id": S}, ["id"])},
    {"name": "list_healers", "description": "The Sentinel healers the router uses for failure recovery.", "inputSchema": _obj({})},
    {"name": "sentinel_check", "description": "Check any output for drift, hallucination, format loss or context overflow and name the healer that fits.",
     "inputSchema": _obj({"request": S, "output": S, "skill_id": S, "context": S}, ["request", "output"])},
    {"name": "heal_skill", "description": "Ask the matching Sentinel healer to diagnose a skill's failure and propose a patch (proposal only, never applied).",
     "inputSchema": _obj({"skill_id": S, "failure": S, "results_path": S, "failure_class": S}, ["skill_id", "failure"])},
    {"name": "sentinel_queue", "description": "Unclassified failures clustered by the self-expanding healer for review.",
     "inputSchema": _obj({"min_size": {"type": "integer"}})},
    {"name": "speak", "description": "Turn Markdown into one short, speech-ready paragraph.", "inputSchema": _obj({"text": S, "max_words": {"type": "integer"}}, ["text"])},
    {"name": "audit_log_query", "description": "Query the local audit log (audit-log Sentinel): routing decisions, MalSkill verdicts, skill executions, heal attempts and outcomes, quarantines. Filter by event, skill, outcome, source, time or text; format json or csv. Logs stay on this machine.",
     "inputSchema": _obj({"event": {"type": "string", "enum": ["skill_execution", "routing_decision", "heal_attempt", "heal_outcome", "malskill_verdict", "quarantine", "other"]},
                         "skill": S, "outcome": S, "source": S, "since": S, "until": S, "text": S,
                         "limit": {"type": "integer"}, "format": {"type": "string", "enum": ["json", "csv"]}})},
    {"name": "audit_log_verify", "description": "Check the local audit log's hash chain and report any edited, removed or reordered entries.", "inputSchema": _obj({})},
    {"name": "style_twin_dashboard", "description": "Style-twin dashboard step: style summary, deciphered prompting level, ranked candidate skills and style conflicts, and whether the loaded modulator profile or the built-in sample is in use.",
     "inputSchema": _obj({"profile": {"type": "object",
                          "description": "Optional modulator output to load (python -m styletwin modulate --out profile.json)"}})},
    {"name": "style_twin_review", "description": "Confirm or edit the style-twin profile before packaging: accept or reject candidate skills, edit traits, set the runtime policy.",
     "inputSchema": _obj({"accepted": {"type": "array", "items": S}, "rejected": {"type": "array", "items": S},
                          "trait_edits": {"type": "object"}, "runtime_policy": S, "confirm": {"type": "boolean"},
                          "profile": {"type": "object", "description": "Optional modulator output to load before reviewing"}})},
    {"name": "style_twin_package", "description": "Request a local draft package of the confirmed style-twin selection. Refused when Balance finds the tier mix too far off or when no delay is configured. Nothing is published.",
     "inputSchema": _obj({"delay_ms": {"type": "number", "description": "P-Delay value for the package in ms, more than 0; needed unless one is configured"},
                          "add_skills": {"type": "array", "items": S, "description": "Library skills to add to the accepted ones"},
                          "balance": {"type": "object", "description": "Balance settings for this package, for example max_share"}})},
    {"name": "balance", "description": "Balance: judge the tier mix of a skill combination against the style-twin proficiency vector. Gives a verdict (balanced, flag, refuse or not_judged), a corrective mix and skills that would fill the gap. Runs nothing.",
     "inputSchema": _obj({"skills": {"type": "array", "items": S, "description": "Skill ids to judge together"},
                          "mix": {"type": "object", "description": "Skills per tier instead of ids, for example coding: 4"},
                          "profile": {"type": "object", "description": "Modulator output or proficiency vector; default: the loaded one"},
                          "overrides": {"type": "object", "description": "Balance settings for this check"}})},
    {"name": "skimmer", "description": "Skimmer (Sentinel): skim a prompt down to the user's own keywords, keeping their order and wording and adding no words. Uses personal keyword patterns from a style-twin profile when given. Runs nothing.",
     "inputSchema": _obj({"text": S, "profile": {"type": "object", "description": "Optional style-twin profile with personal keyword patterns"}}, ["text"])},
    {"name": "polyglot", "description": "Polyglot: detect the language of a request, turn it into a standardized English prompt that keeps the user's keywords, and give a confirmation line in the user's language. Routes nothing.",
     "inputSchema": _obj({"text": S, "language": {**S, "description": "Language code or name instead of detection"},
                          "detect_only": {"type": "boolean", "description": "Only detect the language; no model call"}}, ["text"])},
    {"name": "hallucination_guard", "description": "Hallucination Guard (Sentinel): check the claims in an output (skill names, tiers, counts, tools, commands, versions, links) against the local catalog and manifests. Reports each as verified, unverified or conflict, with a pass or flag verdict. Runs nothing and changes nothing.",
     "inputSchema": _obj({"text": S, "strict": {"type": "boolean", "description": "Flag unverified claims too"}}, ["text"])},
    {"name": "hallucination_fix", "description": "Hallucination Fix (Sentinel): find invented content in interview questions or a seed profile by comparing them with the person's own answers, then correct or quarantine it. Never guesses a replacement.",
     "inputSchema": _obj({"record": {"type": "object", "description": "{answers: [{id, text}], questions: [{id, text, template, slots, fallback}], seed}"}}, ["record"])},
    {"name": "rate_limit_guardian", "description": "Rate-limit Guardian (Sentinel): compare the measured tokens of a session with its quota and answer allow, throttle (with a pause), stop or not_judged.",
     "inputSchema": _obj({"calls": {"type": "array", "description": "Measured tokens per call; null when the provider gave no count"},
                          "session_id": {**S, "description": "Check this Router session instead"},
                          "quota": {"type": "number", "description": "Session quota in tokens; default: the configured one"}, "warn": {"type": "number"}})},
    {"name": "pii_scrubber", "description": "PII Scrubber (Sentinel): replace personal data in a text (emails, phones, cards, ID numbers, addresses, listed names) with placeholders. The report never shows the values.",
     "inputSchema": _obj({"text": S, "names": {"type": "array", "items": S, "description": "Names to replace"}}, ["text"])},
    {"name": "drift_detector", "description": "Drift Detector (Sentinel): compare a skill's measured QG scores, week by week, with its QG baseline: steady, slipping, drifting or not_enough_data.",
     "inputSchema": _obj({"runs": {"type": "array", "description": "QG result files, or rows with skill, date and score"},
                          "baseline": {"type": "object", "description": "QG baseline file, or {skill: score}"}, "tolerance": {"type": "number"},
                          "skill": S, "first_run": {"type": "boolean", "description": "Use the first measured run for a skill without a baseline"}}, ["runs"])},
    {"name": "cost_sentinel", "description": "Cost Sentinel (Sentinel): spend per skill and per request from measured tokens and set prices, with alerts on unusual requests. Without records it reads the local audit log.",
     "inputSchema": _obj({"records": {"type": "array", "description": "Requests, oldest first: skill, request, model, tokens_in, tokens_out or cost"},
                          "prices": {"type": "object", "description": "Price per million tokens: {model: {in, out}}"},
                          "factor": {"type": "number"}, "min_history": {"type": "integer"}, "skill": S})},
    {"name": "p_delay", "description": "P-Delay (Professional Delay): resolve the configurable pause before a skill runs for a tier, skill or request, from tier defaults, per-skill and per-request overrides and the style-twin delay preference. Never waits.",
     "inputSchema": _obj({"tier": {**S, "description": "handy, coding, architecture or sentinel"}, "skill": S,
                          "request_ms": {"type": "number"}, "skill_ms": {"type": "number"},
                          "profile": {"type": "object", "description": "Optional style-twin profile with a delay preference"}})},
    {"name": "discovery_study", "description": "Discovery Stage 1 (Identify): consent-first 7- or 14-day local AI study-period tracker and Ved conversational intake (start, intake_next, intake_answer, record, profile, pause, resume, stop, delete).",
     "inputSchema": _obj({"action": {**S, "description": "start, intake_next, intake_answer, record, profile, pause, resume, stop, or delete"},
                          "study_id": S, "user_id": S, "period_days": {"type": "integer"},
                          "consent_granted": {"type": "boolean"}, "privacy_notice_ack": {"type": "boolean"},
                          "names_to_scrub": {"type": "array", "items": S}, "question_id": S, "answer": S,
                          "prompt_summary": S, "capability_area": S, "language": S, "workflow_type": S,
                          "chained_steps": {"type": "integer"}, "used_tools": {"type": "boolean"},
                          "used_sandbox": {"type": "boolean"}, "token_estimate": {"type": "integer"},
                          "timestamp": S, "storage_dir": S}, ["action"])},
    {"name": "discovery_proficiency_score", "description": "Discovery Stage 2 (Absorb — DRAFT): score current AI proficiency per capability area from a study UsageProfile and compute the gap to a complete skill combination.",
     "inputSchema": _obj({"usage_profile": {"type": "object"}, "goal": S, "max_skills": {"type": "integer"}}, ["usage_profile"])},
    {"name": "discovery_vm_sizing", "description": "Discovery Stage 3 (Virtualize): deterministic, explainable Firebox/Firecracker microVM sizing per skill combination.",
     "inputSchema": _obj({"skills": {"type": "array"}, "languages": {"type": "array", "items": S},
                          "sandbox_requirements": {"type": "object"}, "resource_hints": {"type": "object"},
                          "concurrency": {"type": "integer"}}, ["skills"])},
    {"name": "discovery_handover", "description": "Discovery Stage 4 (Implement): paid handover quote or delivery-machine bundle builder (never free; offline signed entitlement + QG=100 chained gate).",
     "inputSchema": _obj({"action": {**S, "description": "quote or build"}, "customer_id": S,
                          "skills": {"type": "array", "items": S}, "languages": {"type": "array", "items": S},
                          "vm_layout": {"type": "object"}, "gap_score": {"type": "integer"},
                          "qg_chained_score": {"type": "number"}, "qg_alone_scores": {"type": "object"},
                          "entitlement": {"type": "object"}, "verification_key": S,
                          "output_dir": S, "price_table": {"type": "object"}}, ["action", "skills", "vm_layout"])},
    {"name": "router_info", "description": "Version, engine, provider and catalog counts.", "inputSchema": _obj({})},
]


class Server:
    def __init__(self, router: Any = None):
        self._router = router

    @property
    def router(self):
        if self._router is None:
            from .config import RouterConfig
            from .router import Router

            self._router = Router(RouterConfig.from_env())
        return self._router

    def call(self, name: str, a: dict[str, Any]) -> Any:
        r = self.router
        if name == "route_request":
            return r.route(a["request"], a.get("session_id"), a.get("context", ""), a.get("constraints"), a.get("inputs"),
                           a.get("skill"), a.get("clarify", True), a.get("runtime"),
                           delay_ms=a.get("delay_ms"), skim=a.get("skim"), pdelay=a.get("pdelay"), chain=a.get("chain"),
                           guard=a.get("guard"), polyglot=a.get("polyglot"), polyglot_chain=a.get("polyglot_chain"), language_engine=a.get("language_engine"),
                           language=a.get("language"), balance=a.get("balance")).to_dict()
        if name in ("ved_ask", "friday_ask"):  # friday_ask: deprecated alias
            from .ved import VedAdapter

            return VedAdapter(r).handle(a["text"], a.get("session_id")).as_text()
        if name == "resume_session":
            return r.resume(a["session_id"], a["answer"]).to_dict()
        if name == "classify_intent":
            d = r.classify(a["request"]).to_dict()
            d["next_options"] = ["route_request to run it", "search_skills to compare others"]
            return d
        if name == "search_skills":
            hits = r.search(a["query"], int(a.get("limit") or 5), a.get("tier"))
            return {"query": a["query"], "matches": hits,
                    "next_options": [f"route_request with skill {hits[0]['id']}" if hits else "rephrase the query", "list_skills by tier"]}
        if name == "list_skills":
            rows = [s.brief() for s in r.catalog.list(a.get("tier"), a.get("category"))]
            return {"count": len(rows), "skills": rows, "next_options": ["get_skill for details", "route_request to run one"]}
        if name == "get_skill":
            return {**r.get_skill(a["id"]), "next_options": ["route_request with this skill", "search_skills for alternatives"]}
        if name == "list_healers":
            return {"healers": [s.brief() for s in r.catalog.healers()], "next_options": ["sentinel_check an output", "heal_skill to get a patch proposal"]}
        if name == "sentinel_check":
            return r.check_output(a["request"], a["output"], a.get("skill_id"), a.get("context", ""))
        if name == "heal_skill":
            return r.heal(a["skill_id"], a["failure"], a.get("results_path"), a.get("failure_class")).to_dict()
        if name == "sentinel_queue":
            return {"clusters": r.sentinel.queue.clusters(int(a.get("min_size") or 2)), "total": len(r.sentinel.queue.items),
                    "next_options": ["Run the self-expanding healer on a cluster", "Review the drafts"]}
        if name == "speak":
            from .speech import to_speech

            return {"speech": to_speech(a["text"], int(a.get("max_words") or 40))}
        if name == "audit_log_query":
            from . import auditlog

            rows = auditlog.query(event=a.get("event"), skill=a.get("skill"), outcome=a.get("outcome"), source=a.get("source"),
                                  since=a.get("since"), until=a.get("until"), text=a.get("text"),
                                  limit=int(a.get("limit") or 100))
            fmt = a.get("format") or "json"
            if fmt == "csv":
                return {"format": "csv", "count": len(rows), "csv": auditlog.export(rows, "csv"),
                        "next_options": ["audit_log_verify to check the hash chain"]}
            return {"count": len(rows), "entries": rows, "log_dir": str(auditlog.log_dir()),
                    "next_options": ["audit_log_verify to check the hash chain", "audit_log_query with format csv to export"]}
        if name == "audit_log_verify":
            from . import auditlog

            return auditlog.verify()
        if name == "style_twin_dashboard":
            from .styletwin import REVIEW

            if a.get("profile") is not None:
                try:
                    REVIEW.load_profile(a["profile"])
                except ValueError as exc:
                    return {"loaded": False, "error": f"malformed style-twin profile: {exc}"}
            return REVIEW.dashboard()
        if name == "style_twin_review":
            from .styletwin import REVIEW

            if a.get("profile") is not None:
                try:
                    REVIEW.load_profile(a["profile"])
                except ValueError as exc:
                    return {"loaded": False, "error": f"malformed style-twin profile: {exc}"}
            return REVIEW.review(a.get("accepted"), a.get("rejected"), a.get("trait_edits"), a.get("runtime_policy"),
                                 bool(a.get("confirm")))
        if name == "style_twin_package":
            from .styletwin import REVIEW

            return REVIEW.package_request(a.get("delay_ms"), a.get("add_skills"), a.get("balance"), catalog=r.catalog)
        if name == "balance":
            from .balancing import check

            return {**check(r.catalog, a.get("skills"), a.get("mix"), a.get("profile") or r._style_profile(), a.get("overrides")),
                    "next_options": ["balance with a corrected mix", "route_request with balance=true to judge the mix before a skill runs"]}
        if name == "skimmer":
            from . import skimmer

            cfg = skimmer.load_config()
            return {**skimmer.skim(a["text"], a.get("profile"), personal=list(cfg.get("personal_keywords") or []),
                                   drop_repeats=bool(cfg.get("drop_repeats", True))),
                    "next_options": ["route_request with skim=true to use it before a skill runs", "route_request with chain=true to add P-Delay"]}
        if name == "polyglot":
            from . import polyglot, polyglotting

            res = {"language": polyglot.detect(a["text"])} if a.get("detect_only") else polyglotting.standardize(r.provider, a["text"], a.get("language"))
            return {**res, "next_options": ["route_request with polyglot=true to run it", "route_request with polyglot_chain=true to add Skimmer and P-Delay"]}
        if name == "hallucination_guard":
            from .guarding import check_text

            return check_text(r.catalog, a["text"], a.get("strict"))
        if name == "hallucination_fix":
            from .hallucination_fix import fix

            return fix(a["record"])
        if name == "rate_limit_guardian":
            from . import watching

            return watching.quota(r, a.get("calls"), a.get("session_id"), a.get("quota"), a.get("warn"))
        if name == "pii_scrubber":
            from . import watching

            return watching.scrub_text(a["text"], a.get("names"))
        if name == "drift_detector":
            from .drift_detector import detect

            return detect(a.get("baseline"), a["runs"], a.get("tolerance"), a.get("skill"), bool(a.get("first_run")))
        if name == "cost_sentinel":
            from . import watching

            return watching.spend(a.get("records"), a.get("prices"), a.get("factor"), a.get("min_history"), a.get("skill"))
        if name == "p_delay":
            from . import pdelay
            from .styletwin_delay import with_delay_field

            prof = with_delay_field(a["profile"]) if isinstance(a.get("profile"), dict) else None
            return {**pdelay.resolve(a.get("tier", "handy"), a.get("skill"), a.get("request_ms"), a.get("skill_ms"), prof, enabled=not pdelay.switched_off()),
                    "next_options": ["route_request with delay_ms to apply a per-request delay", "SKILLAB_PDELAY=off turns P-Delay off"]}
        if name == "discovery_study":
            from . import discovery as disc

            act = str(a["action"]).strip().lower()
            if act == "start":
                return disc.start_study(
                    str(a.get("user_id") or ""),
                    period_days=int(a.get("period_days", 7)),
                    consent_granted=bool(a.get("consent_granted", False)),
                    privacy_notice_ack=bool(a.get("privacy_notice_ack", False)),
                    storage_dir=a.get("storage_dir"),
                    names_to_scrub=a.get("names_to_scrub"),
                    study_id=a.get("study_id"),
                )
            sid = str(a.get("study_id") or "")
            if act == "intake_next":
                return disc.intake_next_question(sid, storage_dir=a.get("storage_dir"))
            if act == "intake_answer":
                return disc.record_intake_answer(sid, str(a.get("question_id") or ""), str(a.get("answer") or ""), storage_dir=a.get("storage_dir"))
            if act == "record":
                return disc.record_event(
                    sid,
                    prompt_summary=str(a.get("prompt_summary") or ""),
                    capability_area=str(a.get("capability_area") or "general"),
                    language=str(a.get("language") or "en"),
                    workflow_type=str(a.get("workflow_type") or "single_prompt"),
                    chained_steps=int(a.get("chained_steps", 1)),
                    used_tools=bool(a.get("used_tools", False)),
                    used_sandbox=bool(a.get("used_sandbox", False)),
                    token_estimate=int(a.get("token_estimate", 0)),
                    timestamp=a.get("timestamp"),
                    storage_dir=a.get("storage_dir"),
                )
            if act == "profile":
                return disc.build_usage_profile(sid, storage_dir=a.get("storage_dir"))
            if act == "pause":
                return disc.pause_study(sid, storage_dir=a.get("storage_dir"))
            if act == "resume":
                return disc.resume_study(sid, storage_dir=a.get("storage_dir"))
            if act == "stop":
                return disc.stop_study(sid, storage_dir=a.get("storage_dir"))
            if act == "delete":
                return disc.delete_study(sid, storage_dir=a.get("storage_dir"))
            raise ValueError(f"unknown discovery_study action {act!r}")
        if name == "discovery_proficiency_score":
            from . import discovery as disc

            return disc.score_proficiency(a["usage_profile"], goal=a.get("goal"), catalog=r.catalog, max_skills=int(a.get("max_skills", 8)))
        if name == "discovery_vm_sizing":
            from . import discovery as disc

            return disc.size_vms(
                a["skills"],
                languages=a.get("languages"),
                sandbox_requirements=a.get("sandbox_requirements"),
                resource_hints=a.get("resource_hints"),
                concurrency=int(a.get("concurrency", 1)),
            )
        if name == "discovery_handover":
            from . import discovery as disc

            act = str(a["action"]).strip().lower()
            if act == "quote":
                return disc.quote_combination(
                    skills=a["skills"],
                    languages=a.get("languages") or ["en"],
                    vm_layout=a["vm_layout"],
                    gap_score=int(a.get("gap_score", 50)),
                    price_table=a.get("price_table"),
                )
            if act == "build":
                return disc.build_handover(
                    customer_id=str(a.get("customer_id") or ""),
                    skills=a["skills"],
                    languages=a.get("languages") or ["en"],
                    vm_layout=a["vm_layout"],
                    gap_score=int(a.get("gap_score", 50)),
                    qg_chained_score=float(a.get("qg_chained_score", 0.0)),
                    qg_alone_scores=a.get("qg_alone_scores"),
                    entitlement=a.get("entitlement"),
                    verification_key=a.get("verification_key"),
                    output_dir=a.get("output_dir"),
                    price_table=a.get("price_table"),
                )
            raise ValueError(f"unknown discovery_handover action {act!r}")
        if name == "router_info":
            return r.info()
        raise KeyError(f"unknown tool {name!r}")

    def handle(self, msg: dict[str, Any]) -> dict[str, Any] | None:
        mid, method = msg.get("id"), msg.get("method", "")
        if mid is None and method.startswith("notifications/"):
            return None
        try:
            if method == "initialize":
                asked = (msg.get("params") or {}).get("protocolVersion")
                result: Any = {"protocolVersion": asked if asked in PROTOCOLS else PROTOCOLS[1],
                               "capabilities": {"tools": {"listChanged": False}},
                               "serverInfo": {"name": "skillab-router", "version": __version__},
                               "instructions": "Call route_request (or ved_ask for voice) with the user's request. Every result has next_options."}
            elif method == "ping":
                result = {}
            elif method == "tools/list":
                result = {"tools": TOOLS}
            elif method == "tools/call":
                p = msg.get("params") or {}
                try:
                    data = self.call(p.get("name", ""), p.get("arguments") or {})
                    text = data if isinstance(data, str) else json.dumps(data, ensure_ascii=False)
                    result = {"content": [{"type": "text", "text": text}], "isError": False}
                except Exception as exc:  # noqa: BLE001 - tool errors are reported to the client, not raised
                    result = {"content": [{"type": "text", "text": f"error: {type(exc).__name__}: {exc}"}], "isError": True}
            else:
                return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": f"method not found: {method}"}}
        except Exception as exc:  # noqa: BLE001
            return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32603, "message": str(exc)}}
        if mid is None:
            return None
        return {"jsonrpc": "2.0", "id": mid, "result": result}


def serve(server: Server | None = None, stdin: TextIO | None = None, stdout: TextIO | None = None) -> None:
    server = server or Server()
    stdin, stdout = stdin or sys.stdin, stdout or sys.stdout
    # stdio itself is a local pipe started by the client, so there is no header to check; the key guards /mcp.
    from .auth import resolve_key, warn_if_open

    warn_if_open(resolve_key()[0], "MCP server")
    for line in stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            stdout.write(json.dumps({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "parse error"}}) + "\n")
            stdout.flush()
            continue
        msgs = msg if isinstance(msg, list) else [msg]
        replies = [r for r in (server.handle(m) for m in msgs) if r is not None]
        if replies:
            stdout.write(json.dumps(replies if isinstance(msg, list) else replies[0], ensure_ascii=False) + "\n")
            stdout.flush()


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stdin.reconfigure(encoding="utf-8")
    serve()


if __name__ == "__main__":
    main()
