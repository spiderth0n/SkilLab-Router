"""Prepare a skill call (render the SKILL.md entry template, pass context in) and execute it on a provider."""

from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, field
from typing import Any

from .catalog import Catalog, Skill
from .providers import Provider, ProviderError
from .runtimes import provider_for
from .textutil import estimate_tokens

OUTPUT_CONTRACT = (
    "Return ONLY one JSON object, no prose around it, with these keys:\n"
    '  "summary": one or two plain, speech-ready sentences (under 40 words, no Markdown, no URLs),\n'
    '  "response": the main deliverable in Markdown,\n'
    '  "assumptions": a list of assumptions you made (may be empty),\n'
    '  "next_options": 2 or 3 short suggestions for what the user could ask next.\n'
    "Use only facts from the request, the context and the skill instructions. Never invent links, figures or sources;"
    " mark anything uncertain as an assumption."
)
DIRECT_SYSTEM = ("TASK: direct. No skill in the SkilLab catalog matched this request well. Answer briefly and helpfully "
                 "as a general assistant, and suggest which kind of skill could help next.")


@dataclass
class PreparedCall:
    skill_id: str | None
    system: str
    user: str
    request: str
    context: str = ""
    constraints: list[str] = field(default_factory=list)
    max_tokens: int = 1200
    json_mode: bool = True
    repairs: list[str] = field(default_factory=list)
    runtime: str = ""  # "" runs in-process; "firecracker"/"fake" run through skillab_router.runtimes

    @property
    def prompt_tokens(self) -> int:
        return estimate_tokens(self.system) + estimate_tokens(self.user)

    def messages(self) -> list[dict]:
        user = self.user
        if self.repairs:
            user += "\n\nSENTINEL REPAIR (previous attempt failed a check):\n" + "\n".join(f"- {r}" for r in self.repairs)
        return [{"role": "system", "content": self.system}, {"role": "user", "content": user}]

    def to_dict(self) -> dict[str, Any]:
        return {"skill_id": self.skill_id, "system": self.system, "user": self.user, "request": self.request,
                "context": self.context, "constraints": self.constraints, "max_tokens": self.max_tokens,
                "json_mode": self.json_mode, "repairs": self.repairs, "runtime": self.runtime}

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> PreparedCall:
        return cls(**d)


@dataclass
class Attempt:
    raw: str = ""
    finish_reason: str = "stop"
    output: dict[str, Any] | None = None
    parse_error: str = ""
    error: str = ""
    elapsed_ms: int = 0
    model: str = ""
    sandbox: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        return dict(self.__dict__)


def render_template(template: str, values: dict[str, Any]) -> str:
    def sub(m: re.Match) -> str:
        v = values.get(m.group(1))
        if v is None or v == "" or v == []:
            return "(none)"
        if isinstance(v, list):
            return "; ".join(str(x) for x in v)
        return str(v)

    return re.sub(r"\{\{\s*([\w-]+)\s*\}\}", sub, template)


def extract_json(text: str) -> tuple[dict[str, Any] | None, str]:
    t = (text or "").strip()
    if not t:
        return None, "empty output"
    fence = re.search(r"\x60\x60\x60(?:json)?\s*(\{.*?\})\s*\x60\x60\x60", t, re.S)
    if fence:
        t = fence.group(1)
    start, end = t.find("{"), t.rfind("}")
    if start < 0 or end <= start:
        return None, "no JSON object found"
    try:
        data = json.loads(t[start : end + 1])
    except json.JSONDecodeError as exc:
        return None, f"invalid JSON: {exc.msg}"
    if not isinstance(data, dict):
        return None, "JSON is not an object"
    return data, ""


def body_of(skill_md: str) -> str:
    if skill_md.startswith("---"):
        end = skill_md.find("\n---", 3)
        if end > 0:
            return skill_md[end + 4 :].strip()
    return skill_md.strip()


class SkillExecutor:
    def __init__(self, catalog: Catalog, provider: Provider):
        self.catalog = catalog
        self.provider = provider

    def prepare(self, skill: Skill | None, request: str, context: str = "", constraints: list[str] | None = None,
                inputs: dict[str, Any] | None = None, history: str = "") -> PreparedCall:
        constraints = list(constraints or [])
        full_context = "\n\n".join(x for x in (history, context) if x)
        if skill is None:
            user = f"Request: {request}\nContext: {full_context or '(none)'}"
            return PreparedCall(None, DIRECT_SYSTEM + "\n\n" + OUTPUT_CONTRACT, user, request, full_context, constraints)
        md = self.catalog.skill_md(skill)
        instructions = body_of(md) if md else (f"# {skill.name}\n\n{skill.description}\n\n(Full SKILL.md not loaded; "
                                               f"follow the description above.)")
        values = {"request": request, "context": full_context, "constraints": constraints, **(inputs or {})}
        template = skill.template or (f"You are working as: {skill.name} (SkilLab {skill.tier}/{skill.category}).\n\nRequest: {{{{request}}}}\n"
                                      "Context: {{context}}\nConstraints: {{constraints}}\n")
        user = render_template(template, values)
        opts = "\n".join(f"- {o}" for o in skill.next_options) or "- Refine the result."
        system = (f"You are a SkilLab skill running inside SkilLab-Router (SPEEK). Skill: {skill.id} "
                  f"({skill.tier}/{skill.category}, licence {skill.license or 'see source'}).\n\n"
                  f"--- SKILL.md ---\n{instructions}\n--- end SKILL.md ---\n\nSuggested next options:\n{opts}\n\n{OUTPUT_CONTRACT}")
        return PreparedCall(skill.id, system, user, request, full_context, constraints, runtime=skill.runtime)

    def execute(self, call: PreparedCall, profile: dict[str, Any] | None = None) -> Attempt:
        t0 = time.perf_counter()
        att = Attempt(model=getattr(self.provider, "model", ""))
        try:
            provider = provider_for(self.provider, call.runtime, profile)
            comp = provider.complete(call.messages(), max_tokens=call.max_tokens, json_mode=call.json_mode)
            att.raw, att.finish_reason = comp.text or "", comp.finish_reason or "stop"
            att.sandbox = (comp.usage or {}).get("sandbox") if call.runtime else None
        except ProviderError as exc:
            att.error = str(exc)
        except Exception as exc:  # noqa: BLE001 - any provider bug is a failure for the Sentinel to classify
            att.error = f"{type(exc).__name__}: {exc}"
        if not att.error:
            att.output, att.parse_error = extract_json(att.raw)
        att.elapsed_ms = int((time.perf_counter() - t0) * 1000)
        return att
