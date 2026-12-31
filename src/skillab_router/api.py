"""HTTP API (FastAPI, OpenAPI at /docs and /openapi.json), the MCP-over-HTTP endpoint and the PWA.

    skillab-router serve --host 127.0.0.1 --port 8788
Set SKILLAB_ROUTER_KEY (or the older SKILLAB_ROUTER_TOKEN, or [server] key in the config file) to require
"Authorization: Bearer <key>" on /v1/* and /mcp. See auth.py.
"""

from __future__ import annotations

from importlib import resources
from typing import Any

from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from pydantic import BaseModel, Field

from . import __version__
from .catalog import CatalogError
from .graph import GraphError


class RouteBody(BaseModel):
    request: str = Field(..., min_length=1, description="What the user wants, in their own words.")
    session_id: str | None = None
    context: str = ""
    constraints: list[str] = []
    inputs: dict[str, Any] = {}
    skill: str | None = Field(None, description="Force a skill id instead of classifying.")
    clarify: bool = True
    runtime: str | None = Field(None, description="Run the skill call in a sandbox: firecracker (or fake). Default: the skill's own setting.")
    delay_ms: float | None = Field(None, ge=0, description="P-Delay: per-request delay in ms before the skill runs.")
    skim: bool | None = Field(None, description="Skimmer: skim the prompt to the user's keywords before the skill runs.")
    pdelay: bool | None = Field(None, description="P-Delay: turn the delay on or off for this request.")
    chain: bool | None = Field(None, description="Run Skimmer then P-Delay before the skill runs.")
    guard: bool | None = Field(None, description="Hallucination Guard: check the finished output against local facts.")
    polyglot: bool | None = Field(None, description="Polyglot: work on a standardized English prompt and reply in the user's language.")
    language_engine: bool | None = Field(None, description="Language Engine: work in the user's own language, without English in between.")
    polyglot_chain: bool | None = Field(None, description="Run Polyglot, then Skimmer, then P-Delay.")
    language: str | None = Field(None, description="Polyglot: the request's language (code or name). Default: detect it.")
    balance: bool | None = Field(None, description="Balance: judge this skill with the session's recent ones before it runs. Advice only.")


class BalanceBody(BaseModel):
    skills: list[str] = Field([], description="Skill ids to judge together.")
    mix: dict[str, int] = Field({}, description="Skills per tier, instead of or on top of ids, for example {'coding': 4}.")
    profile: dict[str, Any] | None = Field(None, description="Style-twin modulator output or proficiency vector. Default: the loaded one.")
    overrides: dict[str, Any] = Field({}, description="Balance settings for this check, for example {'max_share': 0.9}.")


class StyleTwinPackageBody(BaseModel):
    delay_ms: float | None = Field(None, description="P-Delay value for this package, in ms (more than 0). Needed unless one is configured.")
    add_skills: list[str] = Field([], description="Library skills to add to the accepted ones, for example to fix the mix.")
    balance: dict[str, Any] = Field({}, description="Balance settings for this package, for example {'max_share': 0.9}.")


class HallucinationGuardBody(BaseModel):
    text: str = Field(..., description="The output to check.")
    strict: bool | None = Field(None, description="Flag unverified claims too. Default: the guard's config.")


class HallucinationFixBody(BaseModel):
    answers: list[dict[str, Any] | str] = Field(..., description="What the person said: plain sentences, or [{id, text}].")
    questions: list[dict[str, Any] | str] = Field(default_factory=list, description="Questions to check: plain sentences, or [{id, text, template, slots, fallback}].")
    seed: dict[str, Any] | None = Field(None, description="Seed profile to check.")


class RateLimitBody(BaseModel):
    calls: list[int | dict[str, Any] | None] = Field([], description="Measured tokens per call, or [{tokens}]. null: the provider gave no count.")
    session_id: str | None = Field(None, description="Check this session's measured calls instead.")
    quota: float | None = Field(None, description="Session quota in tokens. Default: the configured one.")
    warn: float | None = Field(None, description="Share of the quota where slowing down starts.")


class PiiScrubberBody(BaseModel):
    text: str = Field(..., description="The text to scrub.")
    names: list[str] = Field([], description="Names to replace, on top of the configured ones.")


class DriftDetectorBody(BaseModel):
    runs: list[dict[str, Any]] = Field(..., description="QG result files, or rows with skill, date and score.")
    baseline: dict[str, Any] | None = Field(None, description="QG baseline file, or {skill: score}.")
    tolerance: float | None = Field(None, description="Points below the baseline that still count as steady. Default: the baseline file's.")
    skill: str | None = None
    first_run: bool = Field(False, description="Use the first measured run for a skill without a baseline.")


class CostSentinelBody(BaseModel):
    records: list[dict[str, Any]] | None = Field(None, description="Requests, oldest first: skill, request, model, tokens_in, tokens_out or cost. Default: the local audit log.")
    prices: dict[str, Any] | None = Field(None, description="Price per million tokens: {model: {in, out}}. Default: the configured ones.")
    factor: float | None = None
    min_history: int | None = None
    skill: str | None = None


class PolyglotBody(BaseModel):
    text: str = Field(..., description="The request, in the user's own language.")
    language: str | None = Field(None, description="Language code or name. Default: detect it.")
    detect_only: bool = Field(False, description="Only detect the language; no model call.")


class SkimmerBody(BaseModel):
    text: str = Field(..., description="The prompt to skim, in the user's own words.")
    profile: dict[str, Any] | None = Field(None, description="Optional style-twin profile with personal keyword patterns.")


class PDelayBody(BaseModel):
    tier: str = "handy"
    skill: str | None = None
    request_ms: float | None = Field(None, ge=0)
    skill_ms: float | None = Field(None, ge=0)
    profile: dict[str, Any] | None = Field(None, description="Optional style-twin profile with a delay preference.")


class ResumeBody(BaseModel):
    answer: str


class ClassifyBody(BaseModel):
    request: str


class CheckBody(BaseModel):
    request: str
    output: str
    skill_id: str | None = None
    context: str = ""


class HealBody(BaseModel):
    skill_id: str
    failure: str
    results_path: str | None = None
    failure_class: str | None = None


class FixBody(BaseModel):
    skill_id: str
    operator: str = Field(..., min_length=1, description="Who is taking the Fix it action (recorded in the audit log).")
    confirm: bool = Field(False, description="Must be true: Fix it is an operator action.")
    name: str = Field("original", description="'original' keeps the skill's name; 'variant' uses <id>-clean.")


class StyleTwinReviewBody(BaseModel):
    profile: dict[str, Any] | None = Field(None, description="Optional modulator output (style_profile, "
                                          "proficiency_vector, candidates) to load before reviewing.")
    accepted: list[str] = Field([], description="Candidate skill ids to accept.")
    rejected: list[str] = Field([], description="Candidate skill ids to reject.")
    trait_edits: dict[str, str] = Field({}, description="Trait kind -> new value.")
    runtime_policy: str | None = Field(None, description="off, suggest-only, apply-with-confirm or auto-apply-in-scope.")
    confirm: bool = Field(False, description="Confirm the profile as shown.")


class StyleTwinProfileBody(BaseModel):
    profile: dict[str, Any] | None = Field(None, description="Modulator output: style_profile, proficiency_vector, "
                                          "candidates (and optional consent_ids).")
    style_profile: dict[str, Any] | None = Field(None, description="Alternative: send the modulator output's keys at top level.")
    proficiency_vector: dict[str, Any] | None = None
    candidates: list[dict[str, Any]] | None = None
    consent_ids: list[str] | None = None
    personal_keywords: list[str] | None = None


class StyleTwinConsentBody(BaseModel):
    source_id: str
    granted: bool = True
    scope_size: int = 0


class SpeechBody(BaseModel):
    text: str
    max_words: int = 40


class VedBody(BaseModel):
    text: str
    session_id: str | None = None
    context: str = ""



class DiscoveryStudyBody(BaseModel):
    action: str = Field(..., description="start, intake_next, intake_answer, record, profile, pause, resume, stop, or delete")
    study_id: str | None = None
    user_id: str | None = None
    period_days: int = 7
    consent_granted: bool = False
    privacy_notice_ack: bool = False
    names_to_scrub: list[str] | None = None
    question_id: str | None = None
    answer: str | None = None
    prompt_summary: str | None = None
    capability_area: str = "general"
    language: str = "en"
    workflow_type: str = "single_prompt"
    chained_steps: int = 1
    used_tools: bool = False
    used_sandbox: bool = False
    token_estimate: int = 0
    timestamp: str | None = None
    storage_dir: str | None = None


class DiscoveryProficiencyBody(BaseModel):
    usage_profile: dict[str, Any]
    goal: str | None = None
    max_skills: int = 8


class DiscoveryVmSizingBody(BaseModel):
    skills: list[Any]
    languages: list[str] | None = None
    sandbox_requirements: dict[str, str] | None = None
    resource_hints: dict[str, dict[str, int]] | None = None
    concurrency: int = 1


class DiscoveryQuoteBody(BaseModel):
    skills: list[str]
    languages: list[str] = Field(default_factory=lambda: ["en"])
    vm_layout: dict[str, Any]
    gap_score: int = 50
    price_table: dict[str, Any] | None = None


class DiscoveryHandoverBody(BaseModel):
    customer_id: str
    skills: list[str]
    languages: list[str] = Field(default_factory=lambda: ["en"])
    vm_layout: dict[str, Any]
    gap_score: int = 50
    qg_chained_score: float = 0.0
    qg_alone_scores: dict[str, float] | None = None
    entitlement: dict[str, Any] | None = None
    verification_key: str | None = None
    output_dir: str | None = None
    price_table: dict[str, Any] | None = None


def create_app(router: Any = None, token: str | None = None) -> FastAPI:
    from .mcp_server import Server
    from .speech import to_speech
    from .ved import VedAdapter

    if router is None:
        from .config import RouterConfig
        from .router import Router

        router = Router(RouterConfig.from_env())
    from .auth import check_bearer, resolve_key, warn_if_open

    token, _source = resolve_key(token)
    warn_if_open(token, "HTTP API and /mcp")
    mcp = Server(router)
    app = FastAPI(title="SkilLab-Router", version=__version__,
                  description="SPEEK's nervous system: classify a request, pick a SkilLab skill, run it, heal failures, "
                              "and answer with speech-ready text and next options.")
    app.state.router = router

    def auth(request: Request) -> None:
        if token and not check_bearer(request.headers.get("authorization", ""), token):
            raise HTTPException(status_code=401, detail="missing or wrong bearer token")

    web = resources.files("skillab_router").joinpath("web")

    @app.get("/", include_in_schema=False)
    def root():
        return RedirectResponse("/app/")

    @app.get("/app/", include_in_schema=False)
    def index():
        return FileResponse(str(web.joinpath("index.html")))

    @app.get("/app/{name}", include_in_schema=False)
    def static(name: str):
        f = web.joinpath(name)
        if "/" in name or ".." in name or not f.is_file():
            raise HTTPException(404)
        return FileResponse(str(f))

    @app.get("/healthz", tags=["meta"])
    def healthz():
        return {"ok": True, "version": __version__}

    @app.get("/v1/info", tags=["meta"], dependencies=[Depends(auth)])
    def info():
        return {**router.info(), "next_options": ["POST /v1/route with a request", "GET /v1/skills?q=..."]}

    @app.post("/v1/route", tags=["route"], dependencies=[Depends(auth)])
    def route(body: RouteBody):
        try:
            return router.route(body.request, body.session_id, body.context, body.constraints, body.inputs, body.skill, body.clarify,
                                body.runtime, delay_ms=body.delay_ms, skim=body.skim, pdelay=body.pdelay,
                                chain=body.chain, guard=body.guard, polyglot=body.polyglot,
                                polyglot_chain=body.polyglot_chain, language=body.language, language_engine=body.language_engine,
                                balance=body.balance).to_dict()
        except ValueError as exc:  # an unknown Polyglot language
            raise HTTPException(400, str(exc)) from exc
        except CatalogError as exc:
            raise HTTPException(404, str(exc)) from exc

    @app.post("/v1/sessions/{session_id}/resume", tags=["route"], dependencies=[Depends(auth)])
    def resume(session_id: str, body: ResumeBody):
        try:
            return router.resume(session_id, body.answer).to_dict()
        except GraphError as exc:
            raise HTTPException(409, str(exc)) from exc

    @app.get("/v1/sessions/{session_id}", tags=["route"], dependencies=[Depends(auth)])
    def session(session_id: str):
        s = router.sessions.get(session_id)
        return {"id": s.id, "turns": s.turns, "pending": router.pending(session_id)}

    @app.post("/v1/classify", tags=["route"], dependencies=[Depends(auth)])
    def classify(body: ClassifyBody):
        return {**router.classify(body.request).to_dict(), "next_options": ["POST /v1/route to run it"]}

    @app.get("/v1/skills", tags=["catalog"], dependencies=[Depends(auth)])
    def skills(q: str | None = None, tier: str | None = None, category: str | None = None, limit: int = 20):
        if q:
            rows = router.search(q, limit, tier)
        else:
            rows = [s.brief() for s in router.catalog.list(tier, category)][:limit]
        return {"count": len(rows), "skills": rows, "next_options": ["GET /v1/skills/{id}", "POST /v1/route with skill=<id>"]}

    @app.get("/v1/skills/{skill_id}", tags=["catalog"], dependencies=[Depends(auth)])
    def skill(skill_id: str):
        try:
            return router.get_skill(skill_id)
        except CatalogError as exc:
            raise HTTPException(404, str(exc)) from exc

    @app.get("/v1/healers", tags=["sentinel"], dependencies=[Depends(auth)])
    def healers():
        return {"healers": [s.brief() for s in router.catalog.healers()]}

    @app.post("/v1/sentinel/check", tags=["sentinel"], dependencies=[Depends(auth)])
    def check(body: CheckBody):
        return router.check_output(body.request, body.output, body.skill_id, body.context)

    @app.post("/v1/sentinel/heal", tags=["sentinel"], dependencies=[Depends(auth)])
    def heal(body: HealBody):
        try:
            return router.heal(body.skill_id, body.failure, body.results_path, body.failure_class).to_dict()
        except CatalogError as exc:
            raise HTTPException(404, str(exc)) from exc

    @app.get("/v1/sentinel/queue", tags=["sentinel"], dependencies=[Depends(auth)])
    def queue(min_size: int = 2):
        return {"clusters": router.sentinel.queue.clusters(min_size), "total": len(router.sentinel.queue.items)}

    @app.get("/v1/malskill/{skill_id}", tags=["malskill"], dependencies=[Depends(auth)])
    def malskill_scan(skill_id: str):
        try:
            rep = router.malskill.report(router.catalog.get(skill_id))
        except CatalogError as exc:
            raise HTTPException(404, str(exc)) from exc
        return {**rep, "fix_it": {"method": "POST", "path": "/v1/malskill/fix",
                                  "body": {"skill_id": skill_id, "operator": "<your-name>", "confirm": True}}}

    @app.post("/v1/malskill/fix", tags=["malskill"], dependencies=[Depends(auth)])
    def malskill_fix(body: FixBody):
        if not body.confirm:
            raise HTTPException(400, "Fix it is an operator action: send confirm=true with the operator's name.")
        try:
            return router.malskill.fix(body.skill_id, body.operator, body.name)
        except CatalogError as exc:
            raise HTTPException(404, str(exc)) from exc
        except Exception as exc:  # noqa: BLE001 - MalSkill refused; nothing changed
            raise HTTPException(409, str(exc)) from exc

    @app.get("/v1/audit-log", tags=["audit-log"], dependencies=[Depends(auth)])
    def audit_log(event: str | None = None, skill: str | None = None, outcome: str | None = None, source: str | None = None,
                  since: str | None = None, until: str | None = None, text: str | None = None, limit: int = 100,
                  format: str = "json"):
        """Query the local audit log (audit-log Sentinel). format=csv returns CSV for an audit. Local only."""
        from . import auditlog

        if format not in ("json", "csv"):
            raise HTTPException(400, "format must be json or csv")
        rows = auditlog.query(event=event, skill=skill, outcome=outcome, source=source, since=since, until=until,
                              text=text, limit=limit or None)
        if format == "csv":
            return Response(auditlog.export(rows, "csv"), media_type="text/csv")
        st = auditlog.status()
        return {"enabled": st["enabled"], "log_dir": st["log_dir"], "count": len(rows), "entries": rows,
                "next_options": ["GET /v1/audit-log/verify to check the hash chain",
                                 "GET /v1/audit-log?format=csv to export for an audit"]}

    @app.get("/v1/audit-log/verify", tags=["audit-log"], dependencies=[Depends(auth)])
    def audit_log_verify():
        """Check the local audit log's hash chain (tamper evidence)."""
        from . import auditlog

        return auditlog.verify()

    @app.get("/v1/audit-log/status", tags=["audit-log"], dependencies=[Depends(auth)])
    def audit_log_status():
        """Where the local audit log is, its size, entry counts and retention settings."""
        from . import auditlog

        return auditlog.status()

    # ------------------------------------------------ style-twin dashboard step (loaded modulator profile, else sample)
    @app.get("/v1/style-twin/dashboard", tags=["style-twin"], dependencies=[Depends(auth)])
    def style_twin_dashboard():
        """Style summary, deciphered prompting level, ranked candidate skills and conflicts (sample data)."""
        from .styletwin import REVIEW

        return REVIEW.dashboard()

    @app.post("/v1/style-twin/profile", tags=["style-twin"], dependencies=[Depends(auth)])
    def style_twin_profile(body: StyleTwinProfileBody):
        """Load a real modulator output (style_profile, proficiency_vector, candidates) into the dashboard step."""
        from .styletwin import REVIEW

        data = body.profile if body.profile is not None else body.model_dump(exclude_none=True)
        try:
            return REVIEW.load_profile(data)
        except ValueError as exc:
            raise HTTPException(400, f"malformed style-twin profile: {exc}") from exc

    @app.post("/v1/style-twin/review", tags=["style-twin"], dependencies=[Depends(auth)])
    def style_twin_review(body: StyleTwinReviewBody):
        """Confirm or edit: accept/reject candidate skills, edit traits, set the runtime policy.

        With a `profile` object in the body, that modulator output is loaded first (400 if malformed)."""
        from .styletwin import REVIEW

        try:
            if body.profile is not None:
                REVIEW.load_profile(body.profile)
            return REVIEW.review(body.accepted, body.rejected, body.trait_edits, body.runtime_policy, body.confirm)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc

    @app.post("/v1/style-twin/consent", tags=["style-twin"], dependencies=[Depends(auth)])
    def style_twin_consent(body: StyleTwinConsentBody):
        """Record a capture consent grant or revocation in the local audit log."""
        from .styletwin import REVIEW

        return REVIEW.consent(body.source_id, body.granted, body.scope_size)

    @app.post("/v1/style-twin/package", tags=["style-twin"], dependencies=[Depends(auth)])
    def style_twin_package(body: StyleTwinPackageBody | None = None):
        """Request a LOCAL draft package of the confirmed selection (nothing is published).

        Refused (requested=false) when Balance finds the tier mix too far off, or when no delay is configured."""
        from .styletwin import REVIEW

        body = body or StyleTwinPackageBody()
        return REVIEW.package_request(body.delay_ms, body.add_skills, body.balance, catalog=router.catalog)

    @app.post("/v1/balance", tags=["balance"], dependencies=[Depends(auth)])
    def balance_check(body: BalanceBody):
        """Balance: judge the tier mix of a skill combination. Nothing is routed."""
        from .balancing import check as balance_mix

        try:
            rep = balance_mix(router.catalog, body.skills, body.mix, body.profile or router._style_profile(), body.overrides)
        except CatalogError as exc:
            raise HTTPException(404, str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        return {**rep, "next_options": ["Check a corrected mix", "Judge the mix before a skill runs: POST /v1/route with balance=true"]}

    @app.get("/v1/balance/config", tags=["balance"], dependencies=[Depends(auth)])
    def balance_config():
        from . import balance

        try:
            return {**balance.load_config(), "config_path": str(balance.config_path())}
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc

    # ------------------------------------------------ Skimmer and P-Delay (independent standalone endpoints)
    @app.post("/v1/skimmer", tags=["skimmer"], dependencies=[Depends(auth)])
    def skimmer_skim(body: SkimmerBody):
        """Skimmer: skim a prompt down to the user's own keywords."""
        from . import skimmer

        cfg = skimmer.load_config()
        return {**skimmer.skim(body.text, body.profile, personal=list(cfg.get("personal_keywords") or []),
                               drop_repeats=bool(cfg.get("drop_repeats", True))),
                "next_options": ["Run it before a skill: POST /v1/route with skim=true", "Combine with P-Delay: chain=true"]}

    @app.get("/v1/skimmer/config", tags=["skimmer"], dependencies=[Depends(auth)])
    def skimmer_config():
        from . import skimmer

        return {**skimmer.load_config(), "config_path": str(skimmer.config_path())}

    @app.post("/v1/polyglot", tags=["polyglot"], dependencies=[Depends(auth)])
    def polyglot_standardize(body: PolyglotBody):
        """Polyglot: detect the language and build the standardized English prompt and its confirmation. Nothing is routed."""
        from . import polyglot, polyglotting

        try:
            res = {"language": polyglot.detect(body.text)} if body.detect_only else polyglotting.standardize(router.provider, body.text, body.language)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        return {**res, "next_options": ["Run it: POST /v1/route with polyglot=true", "Chain it with Skimmer and P-Delay: polyglot_chain=true"]}

    @app.get("/v1/polyglot/config", tags=["polyglot"], dependencies=[Depends(auth)])
    def polyglot_config():
        from . import polyglot

        return {**polyglot.load_config(), "config_path": str(polyglot.config_path()),
                "languages": {c: v[0] for c, v in polyglot.LANGUAGES.items()}}

    @app.post("/v1/hallucination-guard", tags=["hallucination-guard"], dependencies=[Depends(auth)])
    def hallucination_guard_check(body: HallucinationGuardBody):
        """Hallucination Guard: check the claims in a text against the local catalog, tools, commands and known facts."""
        from .guarding import check_text

        return check_text(router.catalog, body.text, body.strict)

    @app.get("/v1/hallucination-guard/config", tags=["hallucination-guard"], dependencies=[Depends(auth)])
    def hallucination_guard_config():
        from . import hallucination_guard as hg

        return {**hg.load_config(), "config_path": str(hg.config_path())}

    @app.post("/v1/hallucination-fix", tags=["hallucination-fix"], dependencies=[Depends(auth)])
    def hallucination_fix_check(body: HallucinationFixBody):
        """Hallucination Fix: correct or quarantine invented content in interview questions or a seed profile."""
        from .hallucination_fix import fix

        return fix(body.model_dump())

    def judged(fn, *args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    @app.post("/v1/rate-limit-guardian", tags=["rate-limit-guardian"], dependencies=[Depends(auth)])
    def rate_limit_check(body: RateLimitBody):
        """Rate-limit Guardian: compare measured tokens with a session quota. Nothing waits and nothing is stored."""
        from . import watching

        return judged(watching.quota, router, body.calls, body.session_id, body.quota, body.warn)

    @app.post("/v1/pii-scrubber", tags=["pii-scrubber"], dependencies=[Depends(auth)])
    def pii_scrub(body: PiiScrubberBody):
        """PII Scrubber: replace personal data in a text. The report never shows the values."""
        from . import watching

        return judged(watching.scrub_text, body.text, body.names)

    @app.post("/v1/drift-detector", tags=["drift-detector"], dependencies=[Depends(auth)])
    def drift_check(body: DriftDetectorBody):
        """Drift Detector: compare weekly QG scores with the baseline."""
        from .drift_detector import detect

        return judged(detect, body.baseline, body.runs, body.tolerance, body.skill, body.first_run)

    @app.post("/v1/cost-sentinel", tags=["cost-sentinel"], dependencies=[Depends(auth)])
    def cost_check(body: CostSentinelBody):
        """Cost Sentinel: spend per skill and per request, from the given requests or the local audit log."""
        from . import watching

        return judged(watching.spend, body.records, body.prices, body.factor, body.min_history, body.skill)

    @app.post("/v1/p-delay/resolve", tags=["p-delay"], dependencies=[Depends(auth)])
    def p_delay_resolve(body: PDelayBody):
        """P-Delay: resolve the delay for a tier, skill or request, without waiting."""
        from . import pdelay
        from .styletwin_delay import with_delay_field

        prof = with_delay_field(body.profile) if body.profile else None
        return {**pdelay.resolve(body.tier, body.skill, body.request_ms, body.skill_ms, prof, enabled=not pdelay.switched_off()),
                "next_options": ["Apply it on a request: POST /v1/route with delay_ms", "Turn P-Delay off: SKILLAB_PDELAY=off"]}

    @app.get("/v1/p-delay/config", tags=["p-delay"], dependencies=[Depends(auth)])
    def p_delay_config():
        from . import pdelay

        return {**pdelay.load_config(), "config_path": str(pdelay.config_path())}


    @app.post("/v1/discovery/study", tags=["discovery"], dependencies=[Depends(auth)])
    def discovery_study(body: DiscoveryStudyBody):
        """Discovery Stage 1 (Identify): consent-first study-period tracker and Ved conversational intake."""
        from . import discovery as disc

        act = body.action.strip().lower()
        if act == "start":
            return judged(
                disc.start_study,
                body.user_id or "",
                period_days=body.period_days,
                consent_granted=body.consent_granted,
                privacy_notice_ack=body.privacy_notice_ack,
                storage_dir=body.storage_dir,
                names_to_scrub=body.names_to_scrub,
                study_id=body.study_id,
            )
        if not body.study_id:
            raise HTTPException(422, "study_id is required for this action")
        if act == "intake_next":
            return judged(disc.intake_next_question, body.study_id, storage_dir=body.storage_dir)
        if act == "intake_answer":
            return judged(disc.record_intake_answer, body.study_id, body.question_id or "", body.answer or "", storage_dir=body.storage_dir)
        if act == "record":
            return judged(
                disc.record_event,
                body.study_id,
                prompt_summary=body.prompt_summary or "",
                capability_area=body.capability_area,
                language=body.language,
                workflow_type=body.workflow_type,
                chained_steps=body.chained_steps,
                used_tools=body.used_tools,
                used_sandbox=body.used_sandbox,
                token_estimate=body.token_estimate,
                timestamp=body.timestamp,
                storage_dir=body.storage_dir,
            )
        if act == "profile":
            return judged(disc.build_usage_profile, body.study_id, storage_dir=body.storage_dir)
        if act == "pause":
            return judged(disc.pause_study, body.study_id, storage_dir=body.storage_dir)
        if act == "resume":
            return judged(disc.resume_study, body.study_id, storage_dir=body.storage_dir)
        if act == "stop":
            return judged(disc.stop_study, body.study_id, storage_dir=body.storage_dir)
        if act == "delete":
            return judged(disc.delete_study, body.study_id, storage_dir=body.storage_dir)
        raise HTTPException(422, f"unknown study action {body.action!r}")

    @app.post("/v1/discovery/proficiency", tags=["discovery"], dependencies=[Depends(auth)])
    def discovery_proficiency(body: DiscoveryProficiencyBody):
        """Discovery Stage 2 (Absorb — DRAFT): score proficiency and compute gap to a complete skill combination."""
        from . import discovery as disc

        return judged(disc.score_proficiency, body.usage_profile, goal=body.goal, catalog=router.catalog, max_skills=body.max_skills)

    @app.post("/v1/discovery/vm-sizing", tags=["discovery"], dependencies=[Depends(auth)])
    def discovery_vm_sizing(body: DiscoveryVmSizingBody):
        """Discovery Stage 3 (Virtualize): deterministic Firebox/Firecracker VM sizing per skill combination."""
        from . import discovery as disc

        return judged(
            disc.size_vms,
            body.skills,
            languages=body.languages,
            sandbox_requirements=body.sandbox_requirements,
            resource_hints=body.resource_hints,
            concurrency=body.concurrency,
        )

    @app.post("/v1/discovery/handover/quote", tags=["discovery"], dependencies=[Depends(auth)])
    def discovery_handover_quote(body: DiscoveryQuoteBody):
        """Discovery Stage 4 (Implement): price a complete skill combination by proficiency gap (paid, never free)."""
        from . import discovery as disc

        return judged(
            disc.quote_combination,
            skills=body.skills,
            languages=body.languages,
            vm_layout=body.vm_layout,
            gap_score=body.gap_score,
            price_table=body.price_table,
        )

    @app.post("/v1/discovery/handover/build", tags=["discovery"], dependencies=[Depends(auth)])
    def discovery_handover_build(body: DiscoveryHandoverBody):
        """Discovery Stage 4 (Implement): build delivery-machine handover bundle (gated by offline paid entitlement + QG=100)."""
        from . import discovery as disc

        return judged(
            disc.build_handover,
            customer_id=body.customer_id,
            skills=body.skills,
            languages=body.languages,
            vm_layout=body.vm_layout,
            gap_score=body.gap_score,
            qg_chained_score=body.qg_chained_score,
            qg_alone_scores=body.qg_alone_scores,
            entitlement=body.entitlement,
            verification_key=body.verification_key,
            output_dir=body.output_dir,
            price_table=body.price_table,
        )

    @app.post("/v1/speech", tags=["ved"], dependencies=[Depends(auth)])
    def speech(body: SpeechBody):
        return {"speech": to_speech(body.text, body.max_words)}

    def ved(body: VedBody):
        return VedAdapter(router).handle(body.text, body.session_id, body.context).to_dict()

    app.post("/v1/ved", tags=["ved"], dependencies=[Depends(auth)])(ved)
    # Deprecated alias from when the segment was called Friday.
    app.post("/v1/friday", tags=["ved"], dependencies=[Depends(auth)], deprecated=True)(ved)

    @app.post("/mcp", tags=["mcp"], dependencies=[Depends(auth)])
    async def mcp_http(request: Request):
        try:
            msg = await request.json()
        except Exception:  # noqa: BLE001
            return JSONResponse({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "parse error"}}, 400)
        if isinstance(msg, list):
            replies = [r for r in (mcp.handle(m) for m in msg) if r is not None]
            return JSONResponse(replies) if replies else Response(status_code=202)
        reply = mcp.handle(msg)
        return JSONResponse(reply) if reply is not None else Response(status_code=202)

    return app


def run(host: str = "127.0.0.1", port: int = 8788) -> None:  # pragma: no cover - starts a server
    import uvicorn

    uvicorn.run(create_app(), host=host, port=port)
