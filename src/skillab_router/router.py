"""The router: receive, classify, select, pass context in, execute, check, heal, respond.

    intake -> classify --skill--> prepare -> execute -> check --ok--> respond
                       --unsure-> clarify (human-in-the-loop interrupt) -> prepare
                       --meta---> meta --follow-up--> prepare
                       --none---> prepare (direct answer, no skill)
                                         check --failure--> heal -> execute   (Sentinel healers, bounded retries)
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from . import __version__, watching
from .catalog import Catalog, Skill, load_catalog
from .classify import Intent, KeywordClassifier, LLMClassifier
from .config import RouterConfig
from .executor import Attempt, PreparedCall, SkillExecutor
from .graph import END, FileCheckpointer, GraphInterrupt, MemoryCheckpointer, StateGraph
from .malskill_gate import MalSkillGate, apply_quarantine
from .providers import Provider, make_provider
from .sentinel import Detection, ProposalQueue, Sentinel
from .session import SessionStore
from .speech import speak_options, to_speech
from .textutil import token_set
from .watching import Meter, WatchedProvider

ORDINALS = {"1": 0, "one": 0, "first": 0, "2": 1, "two": 1, "second": 1, "3": 2, "three": 2, "third": 2}
EXAMPLES = ["Write a cold email to a new sales lead.", "Review my Python function for bugs.",
            "Design a scalable architecture for a booking app."]


@dataclass
class RouteResult:
    session_id: str
    request: str
    status: str  # ok | healed | degraded | needs_input | meta | no_skill | cancelled | error
    speech: str
    display: str
    next_options: list[str]
    intent: dict[str, Any] = field(default_factory=dict)
    skill: dict[str, Any] | None = None
    candidates: list[dict[str, Any]] = field(default_factory=list)
    output: dict[str, Any] = field(default_factory=dict)
    sentinel: dict[str, Any] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)
    interrupt: dict[str, Any] | None = None
    trace: list[dict[str, Any]] = field(default_factory=list)
    engine: str = "builtin"
    provider: dict[str, Any] = field(default_factory=dict)
    version: str = __version__
    sandbox: dict[str, Any] | None = None  # set when the skill call ran in a runtime (e.g. a Firecracker microVM)
    malskill: dict[str, Any] | None = None  # set when MalSkill stopped the skill before it ran
    pacing: dict[str, Any] | None = None  # set when Skimmer and/or P-Delay acted on this request
    hallucination_guard: dict[str, Any] | None = None  # set when Hallucination Guard checked this result
    polyglot: dict[str, Any] | None = None  # set when Polyglot handled this request
    language_engine: dict[str, Any] | None = None  # set when the Language Engine handled this request
    balance: dict[str, Any] | None = None  # set when Balance judged the skill mix before this skill ran
    rate_limit: dict[str, Any] | None = None  # set when a session quota is on and a model was called
    cost: dict[str, Any] | None = None  # set when Cost Sentinel compared this run with earlier ones

    def to_dict(self) -> dict[str, Any]:
        d = dict(self.__dict__)
        if d.get("pacing") is None:
            d.pop("pacing", None)  # unchanged shape when neither Skimmer nor P-Delay acted
        if d.get("hallucination_guard") is None:
            d.pop("hallucination_guard", None)  # unchanged shape when the guard is off
        if d.get("polyglot") is None:
            d.pop("polyglot", None)  # unchanged shape when Polyglot is off
        if d.get("language_engine") is None:
            d.pop("language_engine", None)  # unchanged shape when the Language Engine is off
        if d.get("balance") is None:
            d.pop("balance", None)  # unchanged shape when Balance is off
        for key in ("rate_limit", "cost"):
            if d.get(key) is None:
                d.pop(key, None)  # unchanged shape without a session quota or Cost Sentinel
        return d

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> RouteResult:
        return cls(**{k: v for k, v in d.items() if k in cls.__dataclass_fields__})

    def to_text(self) -> str:
        lines = [self.display.strip(), ""]
        if self.notes:
            lines += [f"Note: {n}" for n in self.notes] + [""]
        lines.append("Next options:")
        lines += [f"  {i}. {o}" for i, o in enumerate(self.next_options, 1)]
        return "\n".join(lines)


class Router:
    def __init__(self, config: RouterConfig | None = None, catalog: Catalog | None = None,
                 provider: Provider | None = None, classifier: Any = None):
        self.config = config or RouterConfig()
        cfg = self.config
        self.catalog = catalog or load_catalog(cfg.catalog, cfg.skills_path, cfg.fetch_remote_skill_md)
        # every model call goes through the watching Sentinels: quota before, personal data around, token count after
        self.meter = Meter()
        self.provider = WatchedProvider(provider or make_provider(cfg.provider), self.meter, lambda: self.sleeper)
        kw = KeywordClassifier(self.catalog, cfg.min_score, cfg.ambiguity_margin, cfg.allow_sentinel_routing)
        self.classifier = classifier or (LLMClassifier(kw, self.provider) if cfg.classifier == "llm" else kw)
        self.quarantined = apply_quarantine(self.catalog)  # quarantined skills are never routed or run
        self.malskill = MalSkillGate(self.catalog, cfg.malskill)
        self.executor = SkillExecutor(self.catalog, self.provider)
        import time as _time

        self.sleeper = _time.sleep  # P-Delay waits through this; tests inject a recorder
        state_dir = cfg.state_dir if cfg.persist_sessions else None
        self.sentinel = Sentinel(self.catalog, cfg.context_budget_tokens,
                                 ProposalQueue(state_dir / "sentinel" / "unclassified.jsonl" if state_dir else None))
        self.sessions = SessionStore(state_dir / "sessions" if state_dir else None)
        checkpointer = FileCheckpointer(state_dir / "checkpoints") if state_dir else MemoryCheckpointer()
        self.engine_name = self._pick_engine(cfg.engine)
        if self.engine_name == "langgraph":
            from .lg_backend import LangGraphEngine

            self.engine = LangGraphEngine(self)
        else:
            self.engine = self.build_graph().compile(checkpointer)

    @staticmethod
    def _pick_engine(name: str) -> str:
        if name in ("langgraph", "auto"):
            try:
                import langgraph  # noqa: F401
            except ImportError:
                if name == "langgraph":
                    raise
                return "builtin"
            return "langgraph"
        return "builtin"

    # ================================================================== public API

    # ------------------------------------------------------------------ numbered suggestions

    _NUMBER = re.compile(r"^\s*(?:#|option\s*)?(\d{1,3})\s*[.):]?\s*$", re.I)

    def _last_options(self, sid: str) -> list[str]:
        last = self.sessions.get(sid).last_result or {}
        return list(last.get("next_options") or [])

    def _number_prompt(self, sid: str, request: str, options: list[str], what: str) -> RouteResult:
        """A friendly reply for a number that picks nothing. Nothing is routed and the session is left as it was."""
        num = (request or "").strip()
        if options:
            listing = "\n".join(f"{i}. {o}" for i, o in enumerate(options, 1))
            msg = (f"There is no option {num} here. Please reply with a number from 1 to {len(options)}, "
                   f"or type your request.\n\n{what}:\n{listing}")
            speech = f"There is no option {num}. Please pick a number from 1 to {len(options)}, or type your request."
        else:
            msg = "There are no numbered suggestions to pick yet. Please type your request, for example: write a cold email."
            speech = "There are no numbered suggestions to pick yet. Please type your request."
        return RouteResult(session_id=sid, request=request, status="meta", speech=speech, display=msg,
                           next_options=options or ["List the skills", "What can you do?"],
                           intent={"kind": "meta", "action": "choose", "reason": "number did not match a suggestion"},
                           notes=[], engine=self.engine_name, provider=self.provider.describe())

    def resolve_number(self, request: str, session_id: str | None) -> tuple[str | None, RouteResult | None]:
        """Map a bare number to the matching suggestion from the previous reply.

        Returns (replacement request or None, prompt result or None). A number that is out of range, or has no
        suggestions to pick from, gets a friendly prompt instead of being routed as a new request.
        """
        if not self._NUMBER.match(request or ""):
            return None, None
        if not session_id:
            return None, self._number_prompt(SessionStore.new_id(), request, [], "")
        if self.pending(session_id):
            return None, None  # a pending question handles numbers itself (see answer_number)
        options = self._last_options(session_id)
        n = int(self._NUMBER.match(request).group(1))
        if options and 1 <= n <= len(options):
            return options[n - 1], None
        return None, self._number_prompt(session_id, request, options, "Suggestions from my last reply")

    def answer_number(self, session_id: str, answer: str) -> RouteResult:
        """Answer a pending question with a number; out-of-range numbers get a prompt and keep the question open."""
        p = self.pending(session_id) or {}
        choices = [c["name"] for c in p.get("choices", [])]
        n = int(self._NUMBER.match(answer).group(1))
        if choices and not 1 <= n <= len(choices):
            res = self._number_prompt(session_id, answer, choices + ["Cancel"], "Choices")
            res.status = "needs_input"
            res.interrupt = p
            return res
        return self._finish(self.engine.invoke(None, thread_id=session_id, resume=answer or "cancel"))

    # ------------------------------------------------------------------ picked suggestions

    @staticmethod
    def _norm_option(text: str) -> str:
        return re.sub(r"\s+", " ", (text or "").strip()).rstrip(".!?").lower()

    def _suggestion_reply(self, sid: str, request: str, msg: str, options: list[str], action: str) -> RouteResult:
        """A direct reply to a picked suggestion. Nothing is classified and the session is left as it was."""
        return RouteResult(session_id=sid, request=request, status="meta", speech=msg.split("\n")[0], display=msg,
                           next_options=options, intent={"kind": "meta", "action": action, "suggestion": action,
                                                         "reason": "picked a suggestion; acted on it without classifying"},
                           notes=[], engine=self.engine_name, provider=self.provider.describe())

    def _previous_skill_run(self, sid: str, skill_id: str, request: str, instruction: str, context: str,
                            suggestion: str) -> RouteResult:
        """Run skill_id on request with an extra instruction, without classifying anything."""
        sess = self.sessions.get(sid)
        sess.prefs["pending_request"] = request
        self.sessions.save(sess)
        res = self.route(request, session_id=sid, context=context, skill=skill_id, clarify=False,
                         constraints=[instruction] if instruction else None)
        res.intent = {**(res.intent or {}), "suggestion": suggestion,
                      "reason": f"picked suggestion '{suggestion}'; used {skill_id} from the session without classifying"}
        res.request = self._picked_text or res.request
        return res

    _picked_text = ""
    _lang: dict[str, Any] | None = None  # the user's language and catalogue words, when the Language Engine handled this request

    def handle_suggestion(self, text: str, session_id: str | None) -> RouteResult | None:
        """If text is one of the suggestions from the previous reply, act on it directly (never classify it)."""
        if not session_id or self.pending(session_id):
            return None
        options = self._last_options(session_id)
        want = self._norm_option(text)
        chosen = next((o for o in options if self._norm_option(o) == want), None)
        if chosen is None or not want:
            return None
        self._picked_text = chosen
        sess = self.sessions.get(session_id)
        last = sess.last_result or {}
        last_skill = (last.get("skill") or {}).get("id") or sess.last_skill
        prev_request = sess.prefs.get("last_request") or last.get("request", "")
        prev_response = (last.get("output") or {}).get("response", "")
        low = want
        if low in ("fix it", "show the malskill report", "run my request again"):
            res = self._malskill_suggestion(session_id, text, low, options, last)
            if res is not None:
                # Remember this reply, so its follow-ups ("Run my request again") can be picked by text or number.
                self.sessions.get(session_id).add_turn(res.to_dict())
                self.sessions.save(self.sessions.get(session_id))
                return res

        def skill_by_name(name: str):
            n = name.strip().lower()
            return next((sk for sk in self.catalog.skills if sk.name.lower() == n or sk.id == n.replace(" ", "-")), None)

        # Follow-ups on the previous result: refine it, or apply the same approach to the next item.
        if low.startswith("refine the result") or low.startswith("refine it"):
            if not last_skill:
                return self._suggestion_reply(session_id, text, "There is no earlier result to refine yet. Please type your request.",
                                              options, "refine")
            ctx = f"Your previous answer:\n{prev_response}" if prev_response else ""
            return self._previous_skill_run(session_id, last_skill, prev_request or last.get("request", ""),
                                            "Refine the previous result: " + chosen, ctx, "refine")
        if low.startswith("apply the same approach") or low.startswith("apply it to the next item"):
            if not last_skill:
                return self._suggestion_reply(session_id, text, "There is no earlier result to reuse yet. Please type your request.",
                                              options, "same-approach")
            sess.prefs["await_next_item"] = last_skill
            self.sessions.save(sess)
            return self._suggestion_reply(session_id, text, f"Sure. What is the next item? I will apply the same approach with "
                                          f"{self.catalog.by_id[last_skill].name}.", ["Cancel"], "same-approach")
        m = re.match(r"^use (.+?) instead$", chosen.strip().rstrip("."), re.I) or \
            re.match(r"^try the (.+?) skill$", chosen.strip().rstrip("."), re.I)
        if m and (sk := skill_by_name(m.group(1))):
            return self._previous_skill_run(session_id, sk.id, prev_request or last.get("request", ""), "", "", "instead")
        m = re.match(r"^ask (.+?) to propose a fix", chosen.strip(), re.I)
        if m and last_skill and (sk := skill_by_name(m.group(1))) and sk.tier == "sentinel":
            target = self.catalog.get(last_skill)
            cls = "unclassified"
            for d in (last.get("sentinel") or {}).get("detections") or []:
                if d.get("healer_id") == sk.id:
                    cls = d.get("cls", cls)
            req = (f"Diagnose the {cls.replace('_', ' ')} failure in the {target.id} skill and propose a patch. "
                   f"Evidence: the previous result was flagged as degraded.")
            res = self.route(req, session_id=session_id, skill=sk.id, clarify=False)
            res.intent = {**(res.intent or {}), "suggestion": "heal"}
            res.request = chosen
            return res
        if low.startswith("export this skill"):
            sid_skill = last_skill or "<skill-id>"
            msg = (f"To export {sid_skill}, use SkilLab-hub, for example `skillab-hub export {sid_skill} --format cursor` "
                   f"(or claude, codex and other formats). To test it, use `skillab-test run {sid_skill}`.")
            return self._suggestion_reply(session_id, text, msg, options, "export")
        m = re.match(r"^list (coding|architecture|handy)?\s*skills$|^list the healers$|^list another tier$", low)
        if m or low in ("list the skills",):
            tier = m.group(1) if m and m.group(1) else ("sentinel" if "healer" in low else None)
            if low == "list another tier":
                return self._suggestion_reply(session_id, text, "Which tier? Coding, architecture, handy or healers.",
                                              ["List coding skills", "List architecture skills", "List the healers"], "list")
            rows = self.catalog.list(tier)
            label = tier or "all"
            msg = f"**{len(rows)} {label} skills**\n\n" + ", ".join(sorted(sk.name for sk in rows)[:60]) + (" …" if len(rows) > 60 else "")
            return self._suggestion_reply(session_id, text, msg,
                                          ["List coding skills", "List architecture skills", "List the healers"], "list")
        if low in ("start something new", "what can you do?"):
            return self._suggestion_reply(session_id, text, "Sure, what would you like to do? Just type your request.",
                                          list(EXAMPLES), "help")
        if low in ("cancel",):
            return self._suggestion_reply(session_id, text, "Okay, cancelled.", list(EXAMPLES), "cancel")
        if low.startswith(("search ", "run one of them", "ask a follow-up")) or low.startswith(("review the diff", "add the proposed",
                "rerun", "review the drafted", "run the matching")):
            hint = {"search": "Type what you are looking for, for example: search coding skills for testing.",
                    }.get(low.split()[0], "Please type what you want next.")
            return self._suggestion_reply(session_id, text, hint, options, "prompt")
        # A suggestion that is itself an example request (for example after "help"): run it as that request.
        if chosen in EXAMPLES:
            return None
        # Any other offered suggestion: never classify its wording; ask what the user wants.
        return self._suggestion_reply(session_id, text, f"Picked: {chosen}\n\nPlease type what you want next.", options, "prompt")

    def route(self, request: str, session_id: str | None = None, context: str = "", constraints: list[str] | None = None,
              inputs: dict[str, Any] | None = None, skill: str | None = None, clarify: bool = True,
              runtime: str | None = None, *, delay_ms: float | None = None, skim: bool | None = None,
              pdelay: bool | None = None, chain: bool | None = None, guard: bool | None = None, polyglot: bool | None = None,
              polyglot_chain: bool | None = None, language: str | None = None, balance: bool | None = None,
              language_engine: bool | None = None) -> RouteResult:
        poly = None
        if getattr(self, "_audit_depth", 0) == 0:
            from . import languaging, polyglotting

            watching.start(self, session_id)
            native = languaging.begin(self, request, session_id, language_engine, {"polyglot": polyglot, "polyglot_chain": polyglot_chain, "language": language})
            self._lang = languaging.for_graph(native["state"])
            poly = polyglotting.begin(self, native["request"], session_id, native["polyglot"])
            request = poly["request"]
            chain = True if chain is None and poly["chain"] else chain
            chain = languaging.default_chain(self._lang, chain)
        self._audit_depth = getattr(self, "_audit_depth", 0) + 1
        try:
            res = self._route(request, session_id, context, constraints, inputs, skill, clarify, runtime,
                              delay_ms=delay_ms, skim=skim, pdelay=pdelay, chain=chain, balance=balance)
        finally:
            self._audit_depth -= 1
        if self._audit_depth == 0:
            self._guard_result(res, guard)
            asked = res.request  # what was routed; Polyglot puts the user's own words back
            polyglotting.finish(self, res, poly)
            languaging.finish(self, res, native["state"])
            watching.finish(self, res)
            watching.watch_cost(res, self._audit_result(res, asked))
        return res

    def resume(self, session_id: str, answer: str) -> RouteResult:
        poly = None
        if getattr(self, "_audit_depth", 0) == 0:
            from . import languaging, polyglotting

            watching.start(self, session_id)
            native = languaging.begin(self, answer, session_id, None, {})
            self._lang = languaging.for_graph(native["state"])
            poly = polyglotting.begin(self, native["request"], session_id, native["polyglot"])
            answer = (self._lang or {}).get("query") or poly["request"]  # skill names are English: match them by catalogue words
        self._audit_depth = getattr(self, "_audit_depth", 0) + 1
        try:
            res = self._resume(session_id, answer)
        finally:
            self._audit_depth -= 1
        if self._audit_depth == 0:
            self._guard_result(res, self.sessions.get(session_id).prefs.get("guard"))
            asked = res.request  # what was routed; Polyglot puts the user's own words back
            polyglotting.finish(self, res, poly)
            languaging.finish(self, res, native["state"])
            watching.finish(self, res)
            watching.watch_cost(res, self._audit_result(res, asked))
        return res

    def _guard_result(self, res: RouteResult, opt: bool | None) -> None:
        """Hallucination Guard (opt-in): check the finished result against local facts before it is returned."""
        from .guarding import plan, review

        sess = self.sessions.get(res.session_id)
        keep = opt if res.status == "needs_input" else None  # a per-request choice also covers the answer to a pending question
        if sess.prefs.get("guard") != keep:
            sess.prefs["guard"] = keep
            self.sessions.save(sess)
        if plan(opt):
            review(self.catalog, res)

    def _audit_result(self, res: RouteResult, asked: str) -> bool:
        """Write the routing decision, MalSkill verdict, skill execution and heal attempts to the local audit log.

        Local only and never fatal: a log problem never changes the reply. SKILLAB_AUDIT_LOG=off turns it off.
        True when this request's skill run is in the log, so Cost Sentinel can compare it.
        """
        logged = False
        from . import auditlog

        if not auditlog.enabled():
            return False
        try:
            skill_id = (res.skill or {}).get("id") or (res.malskill or {}).get("skill_id")
            intent = res.intent or {}
            auditlog.record("routing_decision", source="router", skill=skill_id, outcome=res.status, session=res.session_id,
                            details={"request": asked, "intent": intent.get("kind"), "action": intent.get("action"),
                                     "tier": (res.skill or {}).get("tier"),
                                     "candidates": [c.get("id") for c in (res.candidates or [])[:3]]})
            verdict = self.malskill.verdicts.get(skill_id or "")
            if res.malskill:
                verdict = {"verdict": res.malskill.get("verdict") or res.malskill.get("kind"), "score": res.malskill.get("score"),
                           "reason": res.malskill.get("reason")}
            if skill_id and verdict and self.config.malskill:
                auditlog.record("malskill_verdict", source="router", skill=skill_id, outcome=str(verdict.get("verdict")),
                                session=res.session_id, details={"score": verdict.get("score"), "reason": verdict.get("reason"),
                                                                 "blocked": bool(res.malskill)})
            sent = res.sentinel or {}
            if (skill_id and res.status in ("ok", "healed", "degraded", "error")) or res.malskill:
                auditlog.record("skill_execution", source="router", skill=skill_id,
                                outcome="blocked" if res.malskill else res.status, session=res.session_id,
                                details={"attempts": sent.get("attempts", 0), "provider": (res.provider or {}).get("name"),
                                         "model": (res.provider or {}).get("model"), **self.meter.total(),
                                         "runtime": (res.sandbox or {}).get("runtime") if res.sandbox else None})
                logged = not res.malskill
            heals = sent.get("heals") or []
            for h in heals:
                healer = h.get("healer") or {}
                auditlog.record("heal_attempt", source="router", skill=skill_id, outcome=h.get("cls"), session=res.session_id,
                                details={"healer": healer.get("id") if isinstance(healer, dict) else healer,
                                         "strategy": h.get("strategy"), "attempt": h.get("attempt")})
            if heals:
                auditlog.record("heal_outcome", source="router", skill=skill_id,
                                outcome="healed" if res.status == "healed" else "unresolved", session=res.session_id,
                                details={"heal_attempts": len(heals), "status": res.status,
                                         "unresolved": [d.get("cls") for d in (sent.get("unresolved") or [])]})
        except Exception:  # noqa: BLE001 - logging must never break routing
            pass
        return logged

    def _route(self, request: str, session_id: str | None = None, context: str = "", constraints: list[str] | None = None,
              inputs: dict[str, Any] | None = None, skill: str | None = None, clarify: bool = True,
              runtime: str | None = None, *, delay_ms: float | None = None, skim: bool | None = None,
              pdelay: bool | None = None, chain: bool | None = None, balance: bool | None = None) -> RouteResult:
        sid = session_id or SessionStore.new_id()
        if skill is None:
            if session_id and sess_awaiting(self, session_id) and not self._NUMBER.match(request or ""):
                awaited = self.sessions.get(session_id).prefs.pop("await_next_item")
                self.sessions.save(self.sessions.get(session_id))
                if self._norm_option(request) != "cancel":
                    self._picked_text = (request or "").strip()
                    return self._previous_skill_run(session_id, awaited, (request or "").strip(), "", "", "same-approach")
            picked, prompt = self.resolve_number(request, session_id)
            if prompt is not None:
                return prompt
            if picked is not None:
                request = picked
            elif session_id and self._NUMBER.match(request or "") and self.pending(session_id):
                return self.answer_number(session_id, request)
        if skill is None and session_id:
            if self.pending(session_id):
                names = [c["name"] for c in (self.pending(session_id) or {}).get("choices", [])] + ["Cancel"]
                if any(self._norm_option(n) == self._norm_option(request) for n in names):
                    return self.resume(session_id, request)
            acted = self.handle_suggestion(request, session_id)
            if acted is not None:
                return acted
        state = {"request": (request or "").strip(), "session_id": sid, "context": context or "", "constraints": list(constraints or []),
                 "inputs": dict(inputs or {}), "skill_hint": skill, "clarify": clarify, "runtime": runtime,
                 "pacing_opts": {"delay_ms": delay_ms, "skim": skim, "pdelay": pdelay, "chain": chain}, "balance_opt": balance, "lang": self._lang}
        return self._finish(self.engine.invoke(state, thread_id=sid))

    def _resume(self, session_id: str, answer: str) -> RouteResult:
        if self._NUMBER.match(answer or "") and self.pending(session_id):
            return self.answer_number(session_id, answer)
        return self._finish(self.engine.invoke(None, thread_id=session_id, resume=answer or "cancel"))

    def pending(self, session_id: str) -> dict[str, Any] | None:
        return self.engine.pending(session_id)

    def classify(self, request: str) -> Intent:
        return self.classifier.classify(request)

    def search(self, query: str, limit: int = 5, tier: str | None = None) -> list[dict[str, Any]]:
        return [h.to_dict() for h in self.catalog.search(query, limit=limit, tier=tier)]

    def get_skill(self, skill_id: str) -> dict[str, Any]:
        s = self.catalog.get(skill_id)
        return {**s.to_dict(), "skill_md": self.catalog.skill_md(s)}

    def check_output(self, request: str, output: str, skill_id: str | None = None, context: str = "") -> dict[str, Any]:
        """Run the Sentinel detectors on an output produced elsewhere (for example by Ved's own model)."""
        from .executor import extract_json

        skill = self.catalog.by_id.get(skill_id) if skill_id else None
        data, err = extract_json(output)
        if data is None and output.strip():
            data = {"summary": output.strip().split("\n")[0][:300], "response": output, "next_options": ["(not provided)"]}
            err = ""
        att = Attempt(raw=output, output=data, parse_error=err)
        call = PreparedCall(skill_id, "", "", request, context)
        dets = self.sentinel.check(att, call, skill)
        return {"ok": not dets, "detections": [d.to_dict() for d in dets],
                "healers": [self.sentinel.healer_info(d.healer_id) for d in dets],
                "next_options": ([f"Heal it with {self.sentinel.healer_info(dets[0].healer_id)['name']}", "Re-run the skill"] if dets
                                 else ["Use the output as is", "Ask for a refinement"])}

    def heal(self, skill_id: str, failure: str, results_path: str | None = None, failure_class: str | None = None,
             session_id: str | None = None) -> RouteResult:
        """Ask the matching Sentinel healer to diagnose a skill and propose a patch (never applied)."""
        from .sentinel import healer_id_for

        target = self.catalog.get(skill_id)
        cls = failure_class or self._guess_class(failure)
        healer = healer_id_for(cls, target.tier)
        req = f"Diagnose the {cls.replace('_', ' ')} failure in the {target.id} skill and propose a patch. Evidence: {failure}"
        return self.route(req, session_id=session_id, skill=healer, clarify=False, polyglot=False, balance=False,
                          inputs={"skill_path": target.path, "results_path": results_path or ""})

    @staticmethod
    def _guess_class(text: str) -> str:
        t = text.lower()
        for key, cls in (("overflow", "context_overflow"), ("truncat", "context_overflow"), ("format", "format_loss"),
                         ("json", "format_loss"), ("hallucin", "hallucination"), ("invent", "hallucination"),
                         ("fabricat", "hallucination"), ("drift", "drift"), ("off-topic", "drift"), ("ignored", "drift")):
            if key in t:
                return cls
        return "unclassified"

    def info(self) -> dict[str, Any]:
        return {"name": "SkilLab-Router", "version": __version__, "engine": self.engine_name, "provider": self.provider.describe(),
                "classifier": getattr(self.classifier, "name", "custom"), "catalog": {**self.catalog.counts(), **self.catalog.meta}}

    # ================================================================== graph

    def build_graph(self) -> StateGraph:
        g = StateGraph()
        for name in ("intake", "classify", "meta", "clarify", "prepare", "execute", "check", "heal", "respond"):
            g.add_node(name, getattr(self, f"node_{name}"))
        g.set_entry_point("intake")
        g.add_edge("intake", "classify")
        g.add_conditional_edges("classify", self.after_classify, {"meta": "meta", "clarify": "clarify", "prepare": "prepare"})
        g.add_conditional_edges("meta", self.after_meta, {"prepare": "prepare", "respond": "respond"})
        g.add_conditional_edges("clarify", self.after_clarify, {"prepare": "prepare", "respond": "respond"})
        g.add_edge("prepare", "execute")
        g.add_edge("execute", "check")
        g.add_conditional_edges("check", self.after_check, {"heal": "heal", "respond": "respond"})
        g.add_edge("heal", "execute")
        g.add_edge("respond", END)
        return g

    # ---- nodes (each takes the state and returns a partial update) ----

    def node_intake(self, s: dict[str, Any]) -> dict[str, Any]:
        sess = self.sessions.get(s["session_id"])
        last = sess.last_result or {}
        transient = {"status": None, "output": None, "meta_result": None, "followup": False, "heals": [], "detections": [],
                     "detections_all": [], "attempt": None, "attempts": 0, "skill_id": None, "result": None, "call": None,
                     "balance": None}
        return {**transient, "history": sess.history_text(), "last_skill": sess.last_skill,
                "last_response": (last.get("output") or {}).get("response", ""), "last_result": last or None,
                "last_request": sess.prefs.get("last_request", "")}

    def node_classify(self, s: dict[str, Any]) -> dict[str, Any]:
        hint = s.get("skill_hint")
        if hint:
            skill = self.catalog.get(hint)
            intent = {"kind": "skill", "action": "run", "tier": skill.tier, "confidence": 1.0, "ambiguous": False,
                      "skill_id": skill.id, "reason": "skill named by the caller", "classifier": "explicit",
                      "candidates": [{**skill.brief(), "score": 0.0, "matched": []}], "tier_cues": {}}
            return {"intent": intent, "skill_id": skill.id}
        query = (s.get("lang") or {}).get("query")
        if query is not None:  # native request: the catalogue is searched with the engine's words, the request itself stays as it is
            d = self.classifier.classify(query, allow_meta=False).to_dict()
            return {"intent": d, "skill_id": d.get("skill_id")}
        intent = self.classifier.classify(s["request"], allow_meta=True)
        if intent.kind == "meta" and intent.action == "followup" and not s.get("last_skill"):
            intent = self.classifier.classify(s["request"], allow_meta=False)
        d = intent.to_dict()
        return {"intent": d, "skill_id": intent.skill_id}

    def after_classify(self, s: dict[str, Any]) -> str:
        it = s["intent"]
        if it["kind"] == "meta":
            return "meta"
        if it["kind"] == "skill" and it.get("ambiguous") and s.get("clarify", True):
            return "clarify"
        return "prepare"

    def node_meta(self, s: dict[str, Any]) -> dict[str, Any]:
        action = s["intent"]["action"]
        if action == "followup":
            ctx = "\n\n".join(x for x in (f"Your previous answer:\n{s.get('last_response', '')}", s.get("context", "")) if x.strip())
            return {"skill_id": s["last_skill"], "context": ctx, "followup": True}
        counts = self.catalog.counts()
        if action == "help":
            out = {"summary": f"I route your request to the right one of {counts['total']} SkilLab skills, run it and check the result. Just say what you need.",
                   "response": "**What I can do**\n\n- Pick a skill for everyday work, coding or architecture.\n- Check results for drift, "
                               "invented facts, broken format or overflow, and heal them.\n- Remember the conversation, so you can say "
                               "\"make it shorter\".", "next_options": EXAMPLES}
        elif action == "list":
            tier = next((t for t in ("coding", "architecture", "sentinel", "handy") if t in s["request"].lower()), None)
            tier = tier or ("sentinel" if "healer" in s["request"].lower() else None)
            if tier:
                cats: dict[str, int] = {}
                for sk in self.catalog.list(tier):
                    cats[sk.category] = cats.get(sk.category, 0) + 1
                lines = [f"- **{c}**: {n}" for c, n in sorted(cats.items(), key=lambda kv: -kv[1])]
                out = {"summary": f"There are {counts['by_tier'].get(tier, 0)} {tier} skills in {len(cats)} categories.",
                       "response": f"**{tier.title()} skills by category**\n\n" + "\n".join(lines),
                       "next_options": [f"Search {tier} skills for a topic", "Run one of them on a request", "List another tier"]}
            else:
                bt = counts["by_tier"]
                out = {"summary": f"I have {counts['total']} skills: {bt['handy']} handy, {bt['coding']} coding, {bt['architecture']} architecture and {bt['sentinel']} healers.",
                       "response": "\n".join(f"- **{t}**: {n}" for t, n in bt.items()),
                       "next_options": ["List coding skills", "List architecture skills", "List the healers"]}
        elif action == "repeat":
            last = s.get("last_result") or {}
            if last:
                return {"meta_result": {**last, "status": "meta", "notes": ["Repeated the previous answer."]}}
            out = {"summary": "There's nothing to repeat yet.", "response": "There's nothing to repeat yet.", "next_options": EXAMPLES}
        elif action == "cancel":
            out = {"summary": "Okay, cancelled.", "response": "Okay, cancelled.", "next_options": ["Start something new", "List the skills"]}
        else:
            out = {"summary": "Hi! What can I help you with?", "response": "Hi! What can I help you with?", "next_options": EXAMPLES}
        return {"output": out, "status": "cancelled" if action == "cancel" else "meta"}

    def after_meta(self, s: dict[str, Any]) -> str:
        return "prepare" if s.get("followup") else "respond"

    def clarify_payload(self, s: dict[str, Any]) -> dict[str, Any]:
        cands = s["intent"]["candidates"][:3]
        names = [c["name"] for c in cands]
        question = "Which skill should I use: " + ", ".join(f"{i}. {n}" for i, n in enumerate(names, 1)) + "?"
        return {"question": question, "choices": [{"n": i, "id": c["id"], "name": c["name"], "tier": c["tier"]} for i, c in enumerate(cands, 1)],
                "speech": "I can do that a few ways. Should I use " + " or ".join(names[:3]) + "? Say first, second or third."}

    def clarify_apply(self, s: dict[str, Any], answer: str) -> dict[str, Any]:
        cands = s["intent"]["candidates"][:3]
        a = (answer or "").strip().lower()
        if re.match(r"^(no|none|cancel|stop|never ?mind)\b", a):
            return {"status": "cancelled", "output": {"summary": "Okay, cancelled.", "response": "Okay, cancelled.",
                                                      "next_options": ["Rephrase the request", "List the skills"]}}
        idx = None
        for w in re.findall(r"[a-z0-9]+", a):
            if w in ORDINALS and ORDINALS[w] < len(cands):
                idx = ORDINALS[w]
                break
        if idx is None and re.match(r"^(yes|yeah|sure|ok|okay)\b", a):
            idx = 0
        if idx is None:
            for i, c in enumerate(cands):
                if c["id"] in a or c["name"].lower() in a:
                    idx = i
                    break
        if idx is None:
            aw = token_set(answer)
            overlaps = [len(aw & token_set(c["name"] + " " + c["description"])) for c in cands]
            idx = max(range(len(cands)), key=lambda i: overlaps[i]) if any(overlaps) else 0
        chosen = cands[idx]
        intent = {**s["intent"], "ambiguous": False, "reason": f"user chose {chosen['id']}"}
        intent["candidates"] = [chosen] + [c for c in s["intent"]["candidates"] if c["id"] != chosen["id"]]
        intent["skill_id"] = chosen["id"]
        return {"skill_id": chosen["id"], "intent": intent}

    def node_clarify(self, s: dict[str, Any]) -> dict[str, Any]:
        if "_resume" not in s:
            raise GraphInterrupt(self.clarify_payload(s))
        return self.clarify_apply(s, s["_resume"])

    def after_clarify(self, s: dict[str, Any]) -> str:
        return "respond" if s.get("status") == "cancelled" else "prepare"

    def _style_profile(self) -> dict[str, Any] | None:
        """The loaded style-twin profile (never the built-in sample), or None."""
        try:
            from .styletwin import REVIEW

            REVIEW._sync()
            if REVIEW.profile_source != "loaded":
                return None
            return {"style_profile": REVIEW.profile, "proficiency_vector": REVIEW.vector, "personal_keywords": REVIEW.keywords}
        except Exception:  # noqa: BLE001 - style-twin is optional
            return None

    def _style_note(self, skill: Any) -> str:
        """The auto-apply-in-scope policy: a skill the user accepted is told the user's style. Every other policy adds nothing."""
        profile = self._vm_profile()
        if not skill or not profile or profile["style_profile"].get("runtime_policy") != "auto-apply-in-scope":
            return ""
        from .styletwin import REVIEW

        if not any(c["skill_id"] == skill.id and c["accepted"] for c in REVIEW.candidates):
            return ""
        return f"\n\n--- USER STYLE (approved for this skill) ---\n{REVIEW.summary()}\n--- end USER STYLE ---"

    def _vm_profile(self) -> dict[str, Any] | None:
        """The profile a sandbox gets when it starts: only one the user has reviewed, and never with the policy "off"."""
        profile = self._style_profile()
        if not profile or profile["style_profile"].get("runtime_policy") == "off":
            return None
        from .styletwin import REVIEW

        return profile if REVIEW.review_status != "pending" else None

    def _pace(self, s: dict[str, Any], skill: Any) -> tuple[dict[str, Any] | None, str]:
        """Skimmer and P-Delay, just before the skill call is prepared and executed.

        Routing has already happened on the original request. Skimmer (opt-in) skims the request that goes into
        the skill call; P-Delay waits its configured delay. With the chain flag, Skimmer runs first, then P-Delay.
        """
        from .pacing import plan

        opts = s.get("pacing_opts") or {}
        p = plan(opts, chain_default=self.config.chain_skimmer_pdelay)
        request = s["request"]
        info: dict[str, Any] = {}
        if p["skim"]:
            from . import languaging, skimmer

            profile = self._style_profile()
            cfg = skimmer.load_config()
            res = skimmer.skim(request, profile, personal=list(cfg.get("personal_keywords") or []),
                               drop_repeats=bool(cfg.get("drop_repeats", True)), pack=languaging.pack(s.get("lang")))
            if res["skimmed"]:
                request = res["skimmed"]
            info["skimmer"] = {"original": res["original"], "skimmed": request, "keywords": res["keywords"],
                               "removed": res["removed"], "personal_kept": res["personal_kept"],
                               "style_twin_patterns": bool(skimmer.personal_patterns(profile))}
        if p["delay"]:
            from . import pdelay

            profile = self._style_profile()
            style_ms = self._style_delay(profile)
            tier = skill.tier if skill is not None else None
            on = opts.get("pdelay")
            if on is None and pdelay.switched_off():
                on = False  # the explicit global off switch wins over per-request values
            elif on is None and (opts.get("delay_ms") is not None or p["chain"]):
                on = True  # a per-request delay or the chain turns P-Delay on for this request
            r = pdelay.resolve(tier, skill.id if skill is not None else None, opts.get("delay_ms"), None,
                               {"delay_ms": style_ms} if style_ms is not None else None, enabled=on)
            applied = pdelay.apply(r["delay_ms"], self.sleeper)
            info["p_delay"] = {**r, "applied_ms": applied}
        if info:
            info["chain"] = bool(p["skim"] and p["delay"] and p["chain"])
            info["order"] = [k for k in ("skimmer", "p_delay") if k in info]
        return (info or None), request

    @staticmethod
    def _style_delay(profile: dict[str, Any] | None) -> int | None:
        if not profile:
            return None
        from . import pdelay

        v = pdelay.style_delay_ms(profile)
        if v is not None:
            return v
        # derive from captured timing metadata if the profile carries it
        from .styletwin_delay import derive_delay_ms

        return derive_delay_ms(profile)

    def node_prepare(self, s: dict[str, Any]) -> dict[str, Any]:
        skill = self.catalog.by_id.get(s.get("skill_id") or "")
        from .balancing import before_run

        balance = before_run(self, s["session_id"], s["request"], skill, s.get("balance_opt"))
        pacing, exec_request = self._pace(s, skill)
        call = self.executor.prepare(skill, exec_request, s.get("context", ""), s.get("constraints"), s.get("inputs"), s.get("history", ""))
        if s.get("runtime"):
            call.runtime = s["runtime"]
        call.system += self._style_note(skill)
        if s.get("lang"):
            from .languaging import answer_note

            call.system += answer_note(s["lang"])
        block = self.malskill.check(skill)
        if block:  # MalSkill pre-execution check: a malicious skill never runs
            return {"call": call.to_dict(), "attempts": 0, "heals": [], "detections_all": [], "detections": [], "malskill_block": block,
                    "pacing": pacing, "balance": balance}
        heals, dets = [], []
        if self.config.sentinel:
            det = self.sentinel.preflight(call, skill.tier if skill else None)
            if det:
                call, strategy = self.sentinel.repair(det, call, None)
                dets.append(det.to_dict())
                heals.append(self.sentinel.record(det, skill, strategy, 0).to_dict())
        return {"call": call.to_dict(), "attempts": 0, "heals": heals, "detections_all": dets, "detections": [], "pacing": pacing, "balance": balance}

    def node_execute(self, s: dict[str, Any]) -> dict[str, Any]:
        if s.get("malskill_block"):
            return {"attempt": Attempt(error="blocked by MalSkill").to_dict(), "attempts": s.get("attempts", 0) + 1}
        call = PreparedCall.from_dict(s["call"])
        profile = self._vm_profile() if call.runtime else None
        att = self.executor.execute(call, profile) if profile else self.executor.execute(call)
        if self.meter.stopped:  # Rate-limit Guardian: keep an earlier attempt when there is one, and never heal what did not run
            return {"rate_stop": self.meter.report} if s.get("attempts", 0) else {"rate_stop": self.meter.report, "attempt": att.to_dict()}
        return {"attempt": att.to_dict(), "attempts": s.get("attempts", 0) + 1}

    def node_check(self, s: dict[str, Any]) -> dict[str, Any]:
        if s.get("rate_stop"):
            return {}
        if not self.config.sentinel or s.get("malskill_block"):
            return {"detections": []}
        skill = self.catalog.by_id.get(s.get("skill_id") or "")
        att = Attempt(**s["attempt"])
        dets = [d.to_dict() for d in self.sentinel.check(att, PreparedCall.from_dict(s["call"]), skill)]
        return {"detections": dets, "detections_all": s.get("detections_all", []) + dets}

    def after_check(self, s: dict[str, Any]) -> str:
        if s.get("rate_stop"):
            return "respond"
        if s.get("detections") and s.get("attempts", 0) <= self.config.max_heal_attempts:
            return "heal"
        return "respond"

    def node_heal(self, s: dict[str, Any]) -> dict[str, Any]:
        skill = self.catalog.by_id.get(s.get("skill_id") or "")
        det = Detection(**s["detections"][0])
        call, strategy = self.sentinel.repair(det, PreparedCall.from_dict(s["call"]), Attempt(**s["attempt"]))
        rec = self.sentinel.record(det, skill, strategy, s.get("attempts", 0))
        return {"call": call.to_dict(), "heals": s.get("heals", []) + [rec.to_dict()]}

    def node_respond(self, s: dict[str, Any]) -> dict[str, Any]:
        return {"result": self._build_result(s)}

    # ================================================================== results

    def _skill_card(self, skill: Skill) -> dict[str, Any]:
        return {**skill.brief(), "origin": skill.origin, "source": skill.source,
                "url": f"https://github.com/spiderth0n/SkilLab-SKILLS/tree/main/{skill.path}" if skill.path else None}

    def _build_result(self, s: dict[str, Any]) -> dict[str, Any]:
        if s.get("meta_result"):
            r = dict(s["meta_result"])
            r["session_id"], r["request"] = s["session_id"], s["request"]
            return r
        if s.get("malskill_block"):
            return self._malskill_result(s)
        if s.get("rate_stop") and not s.get("attempts"):
            return self._rate_limit_result(s)
        skill = self.catalog.by_id.get(s.get("skill_id") or "")
        intent = s.get("intent") or {}
        notes: list[str] = []
        status = s.get("status")
        output = s.get("output")
        if status not in ("meta", "cancelled"):
            att = Attempt(**s["attempt"]) if s.get("attempt") else Attempt(error="not executed")
            dets = [Detection(**d) for d in s.get("detections", [])]
            if dets:
                output, notes = self.sentinel.salvage(att, dets, skill)
                status = "degraded"
            else:
                output = dict(att.output or {})
                status = "healed" if s.get("heals") else ("ok" if skill else "no_skill")
            if status == "no_skill":
                notes.append("No skill matched well, so this is a direct answer.")
        from .balancing import note as balance_note

        if balance_note(s.get("balance")):
            notes.append(balance_note(s["balance"]))
        fb_warn = getattr(self.provider, "fallback_warning", None)
        if fb_warn and fb_warn not in notes:
            notes.append(fb_warn)
        output = output or {}
        opts: list[str] = []
        for o in list(output.get("next_options") or []) + (skill.next_options if skill else []):
            if isinstance(o, str) and o.strip() and o not in opts:
                opts.append(o.strip())
        cands = intent.get("candidates") or []
        if skill and len(cands) > 1 and status not in ("meta", "cancelled"):
            opts.append(f"Use {cands[1]['name']} instead.")
        if status == "no_skill" and cands:
            opts.insert(0, f"Try the {cands[0]['name']} skill.")
        if status == "degraded" and s.get("heals"):
            opts.insert(0, f"Ask {s['heals'][-1]['healer']['name']} to propose a fix for this skill.")
        fb_opts = list(getattr(self.provider, "fallback_next_options", None) or [])
        if fb_opts and fb_opts[0] not in opts:
            opts = (opts[:3] + [fb_opts[0]]) if opts else fb_opts[:3]
        opts = opts[:4] or EXAMPLES
        summary = output.get("summary") or ""
        speech = to_speech(summary or output.get("response", ""), self.config.speech_max_words)
        if status == "degraded":
            speech = to_speech(speech + " " + notes[0] if notes else speech, self.config.speech_max_words + 15)
        spoken = (speech + " " + (", ".join(o.rstrip(".") for o in opts[:2]) + "." if s.get("lang") else speak_options(opts))).strip()
        header = f"**{skill.name}** ({skill.tier}/{skill.category})\n\n" if skill and status not in ("meta", "cancelled") else ""
        display = header + (output.get("response") or summary)
        result = RouteResult(
            session_id=s["session_id"], request=s["request"], status=status, speech=spoken, display=display, next_options=opts,
            intent={k: v for k, v in intent.items() if k != "candidates"}, skill=self._skill_card(skill) if skill and status not in ("meta", "cancelled") else None,
            candidates=cands[:3], output=output,
            sentinel={"enabled": self.config.sentinel, "attempts": s.get("attempts", 0), "detections": s.get("detections_all", []),
                      "heals": s.get("heals", []), "unresolved": s.get("detections", [])},
            notes=notes, trace=[], engine=self.engine_name, provider=self.provider.describe(),
            sandbox=(s.get("attempt") or {}).get("sandbox"), pacing=s.get("pacing") or None,
            balance=s.get("balance"))
        return result.to_dict()

    def _rate_limit_result(self, s: dict[str, Any]) -> dict[str, Any]:
        """The quota left no room for this call, so nothing was sent to the model."""
        rep = s["rate_stop"]
        speech = to_speech("I didn't run that, because this session's token quota has no room for it.", self.config.speech_max_words)
        return RouteResult(session_id=s["session_id"], request=s["request"], status="blocked", speech=speech,
                           display=f"**I didn't run this.** {rep['summary']}\n\nRaise the quota (SKILLAB_SESSION_QUOTA) or start a new session.",
                           next_options=["Start something new"], intent={k: v for k, v in (s.get("intent") or {}).items() if k != "candidates"},
                           candidates=(s.get("intent") or {}).get("candidates", [])[:3], engine=self.engine_name,
                           provider=self.provider.describe()).to_dict()

    def _malskill_result(self, s: dict[str, Any]) -> dict[str, Any]:
        b = s["malskill_block"]
        intent = {k: v for k, v in (s.get("intent") or {}).items() if k != "candidates"}
        if b["kind"] == "unavailable":
            msg = (f"I didn't run {b['skill_id']}: every skill must pass MalSkill first, and MalSkill is not installed. "
                   f"{b['reason'].split('. ', 1)[-1]} To skip the check, set SKILLAB_ROUTER_MALSKILL=0.")
            opts = ["Start something new"]
        else:
            msg = (f"**I didn't run {b['skill_name']}.** MalSkill flagged it as {b['verdict']} (risk {b['score']}/100).\n\n"
                   f"{b['reason']}\n\nThe operator who manages the skill library can choose **Fix it**: MalSkill builds a clean "
                   f"replacement without the flagged parts, quarantines the original (it is kept, not deleted) and logs the action.")
            opts = (["Fix it", "Show the MalSkill report", "Start something new"] if b.get("fixable")
                    else ["Show the MalSkill report", "Start something new"])
        speech = to_speech(f"I didn't run that skill. MalSkill flagged it as {b.get('verdict', 'unchecked')}.", self.config.speech_max_words)
        return RouteResult(session_id=s["session_id"], request=s["request"], status="blocked", speech=speech, display=msg,
                           next_options=opts, intent=intent, candidates=(s.get("intent") or {}).get("candidates", [])[:3],
                           notes=["Blocked by the MalSkill pre-execution check."], engine=self.engine_name,
                           provider=self.provider.describe(), malskill=b).to_dict()

    def _malskill_suggestion(self, sid: str, text: str, low: str, options: list[str], last: dict[str, Any]) -> RouteResult | None:
        """Fix it and the report, picked from a MalSkill block. Fix it is the operator's own action."""
        import os

        b = last.get("malskill") or {}
        sess = self.sessions.get(sid)
        if low == "fix it" and b.get("kind") == "malicious":
            operator = self.config.operator or os.environ.get("SKILLAB_OPERATOR") or f"router chat operator (session {sid})"
            try:
                rec = self.malskill.fix(b["skill_id"], operator)
            except Exception as exc:  # noqa: BLE001 - report, change nothing
                return self._suggestion_reply(sid, text, f"Fix it didn't go through, and nothing was changed: {exc}",
                                              ["Show the MalSkill report", "Start something new"], "malskill-fix")
            sess.prefs["malskill_fixed"] = rec["replacement_id"]
            sess.prefs["malskill_request"] = last.get("request", "")
            self.sessions.save(sess)
            msg = (f"**Fixed.** {rec['id']} is quarantined at {rec['quarantined_path']} (kept, not deleted). The clean replacement "
                   f"{rec['replacement_id']} scans safe (risk {rec['replacement_score']}/100) and is now in the library. "
                   f"Left out: {', '.join(rec['removed']) or 'nothing'}. Logged for {rec['operator']} at {rec['at']}.")
            return self._suggestion_reply(sid, text, msg, ["Run my request again", "Start something new"], "malskill-fix")
        if low == "show the malskill report" and b:
            msg = f"**MalSkill report for {b.get('skill_id')}**\n\n{b.get('reason', '')}\n\n~~~diff\n{b.get('diff', '')}\n~~~"
            res = self._suggestion_reply(sid, text, msg, [o for o in options if o != "Show the MalSkill report"], "malskill-report")
            res.malskill = b  # keep the block, so Fix it can still be picked after the report
            return res
        if low == "run my request again" and sess.prefs.get("malskill_fixed"):
            skill_id, request = sess.prefs.pop("malskill_fixed"), sess.prefs.pop("malskill_request", "")
            self.sessions.save(sess)
            return self._previous_skill_run(sid, skill_id, request or sess.prefs.get("last_request", ""), "", "", "malskill-rerun")
        return None

    def _finish(self, state: dict[str, Any]) -> RouteResult:
        sid = state["session_id"]
        trace = state.get("_trace", [])
        if state.get("__status__") == "interrupted":
            p = state["__interrupt__"]
            res = RouteResult(session_id=sid, request=state["request"], status="needs_input", speech=p["speech"],
                              display=p["question"], next_options=[c["name"] for c in p["choices"]] + ["Cancel"],
                              intent={k: v for k, v in state["intent"].items() if k != "candidates"},
                              candidates=state["intent"]["candidates"][:3], interrupt=p, trace=trace,
                              sentinel={"enabled": self.config.sentinel, "attempts": 0, "detections": [], "heals": [], "unresolved": []},
                              engine=self.engine_name, provider=self.provider.describe())
            return res
        res = RouteResult.from_dict(state["result"])
        res.trace = trace
        sess = self.sessions.get(sid)
        sess.add_turn(res.to_dict())
        if res.skill and res.status in ("ok", "healed", "degraded") and not (res.intent or {}).get("suggestion"):
            sess.prefs["last_request"] = res.request
        if res.skill and res.status in ("ok", "healed", "degraded") and (res.intent or {}).get("suggestion") == "instead":
            sess.prefs["last_request"] = sess.prefs.get("pending_request", sess.prefs.get("last_request", ""))
        self.sessions.save(sess)
        return res


def sess_awaiting(router: Router, sid: str) -> bool:
    return bool(router.sessions.get(sid).prefs.get("await_next_item")) and not router.pending(sid)
