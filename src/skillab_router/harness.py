"""Scenario harness: replay scripted conversations through the router and check every turn.

The harness idea, a layer between the client and the model that injects session context and tracks each task,
follows wess/vive (MIT). Here it is used for testing: a scenario is a list of turns, each with expectations
about the intent, the chosen skill or tier, the status, healing and the speech output.

    name: cold email then shorter
    provider: fake
    steps:
      - say: Write a cold email to a new sales lead
        expect: {status: ok, tier: handy, has_options: true, speech_max_words: 60}
      - say: make it shorter
        expect: {same_skill: true}
"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

from .router import Router, RouteResult


def load_scenario(path: str | Path) -> dict[str, Any]:
    p = Path(path)
    text = p.read_text(encoding="utf-8")
    if p.suffix in (".yaml", ".yml"):
        import yaml

        return yaml.safe_load(text)
    return json.loads(text)


def _check(exp: dict[str, Any], res: RouteResult, prev: RouteResult | None) -> list[str]:
    errs = []
    skill = res.skill or {}
    if "status" in exp:
        allowed = exp["status"] if isinstance(exp["status"], list) else [exp["status"]]
        if res.status not in allowed:
            errs.append(f"status {res.status!r} not in {allowed}")
    if "skill" in exp and skill.get("id") != exp["skill"]:
        errs.append(f"skill {skill.get('id')!r} != {exp['skill']!r}")
    if "skill_in" in exp and skill.get("id") not in exp["skill_in"]:
        errs.append(f"skill {skill.get('id')!r} not in {exp['skill_in']}")
    if "tier" in exp and skill.get("tier") != exp["tier"]:
        errs.append(f"tier {skill.get('tier')!r} != {exp['tier']!r}")
    if "intent" in exp and res.intent.get("kind") != exp["intent"] and res.intent.get("action") != exp["intent"]:
        errs.append(f"intent {res.intent.get('kind')}/{res.intent.get('action')} != {exp['intent']!r}")
    if "healed" in exp:
        classes = [h["cls"] for h in res.sentinel.get("heals", [])]
        if exp["healed"] not in classes:
            errs.append(f"expected a {exp['healed']} heal, got {classes}")
    if "healer" in exp:
        ids = [h["healer"]["id"] for h in res.sentinel.get("heals", [])]
        if exp["healer"] not in ids:
            errs.append(f"expected healer {exp['healer']}, got {ids}")
    if exp.get("has_options") and not res.next_options:
        errs.append("no next options")
    if "speech_max_words" in exp and len(res.speech.split()) > exp["speech_max_words"]:
        errs.append(f"speech has {len(res.speech.split())} words")
    if exp.get("same_skill") and (not prev or not prev.skill or skill.get("id") != prev.skill.get("id")):
        errs.append("did not reuse the previous skill")
    if "speech_contains" in exp and exp["speech_contains"].lower() not in res.speech.lower():
        errs.append(f"speech lacks {exp['speech_contains']!r}")
    return errs


def run_scenario(scenario: dict[str, Any], factory: Callable[[dict[str, Any]], Router] | None = None) -> dict[str, Any]:
    from .config import RouterConfig

    def default_factory(sc: dict[str, Any]) -> Router:
        return Router(RouterConfig(provider=sc.get("provider", "fake"), engine=sc.get("engine", "builtin")))

    router = (factory or default_factory)(scenario)
    sid, prev, steps = None, None, []
    for i, step in enumerate(scenario.get("steps", []), 1):
        if "answer" in step:
            res = router.resume(sid, step["answer"])
        else:
            res = router.route(step["say"], session_id=sid, context=step.get("context", ""), skill=step.get("skill"))
        sid = res.session_id
        errs = _check(step.get("expect") or {}, res, prev)
        steps.append({"step": i, "input": step.get("say") or step.get("answer"), "status": res.status,
                      "skill": (res.skill or {}).get("id"), "ok": not errs, "errors": errs})
        if res.status != "needs_input":
            prev = res
    return {"name": scenario.get("name", "scenario"), "passed": all(s["ok"] for s in steps), "steps": steps}
