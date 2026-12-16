"""The offline fake model: deterministic, free, no network. The default provider in tests and demos."""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from typing import Any

from .base import Capabilities, Completion, ModelProvider, ProviderError, register_provider

FAULTS = ("format_loss", "drift", "hallucination", "overflow", "error", "empty")
_SECTION = re.compile(r"^##\s+How to work\s*$(.*?)(?=^##\s|\Z)", re.M | re.S)


def _field(prompt: str, label: str) -> str:
    m = re.search(rf"^{label}:\s*(.*)$", prompt, re.M)
    v = m.group(1).strip() if m else ""
    return "" if v in ("(none)", "") else v


@register_provider
class FakeProvider(ModelProvider):
    """Execution prompts get a JSON reply in the SkilLab output shape (summary, response, assumptions, next_options) built
    from the request, the skill name and the SKILL.md "How to work" steps. Classification prompts get the first listed skill.

    Faults exercise the Sentinel path. Spec "fake:drift,format_loss" misbehaves on the first and second execution calls, in
    order; a trailing "!" ("fake:overflow!") repeats the first fault on every call.
    """

    name = "fake"
    aliases = ("mock", "offline")
    description = "Deterministic offline model for tests and demos (no network, no key)."
    default_model = "fake-deterministic"
    capabilities = Capabilities(streaming=True, json_mode=True, offline=True, requires_key=False, local=True)

    def __init__(self, faults: list[str] | None = None, persistent: bool = False, model: str | None = None, transport: Any = None):
        super().__init__(model=self.default_model, transport=transport)
        for fault in faults or []:
            if fault not in FAULTS:
                raise ProviderError(f"unknown fake fault {fault!r}; choose from {', '.join(FAULTS)}")
        self.faults = list(faults or [])
        self.persistent = persistent
        self.calls: list[list[dict]] = []
        self._exec_calls = 0

    @classmethod
    def from_spec(cls, rest: str, settings: dict[str, Any], transport: Any = None) -> FakeProvider:
        rest = rest or ""
        return cls(faults=[x for x in rest.rstrip("!").split(",") if x], persistent=rest.endswith("!"))

    def complete(self, messages: list[dict], max_tokens: int = 1200, json_mode: bool = False) -> Completion:
        self.calls.append(messages)
        system = "\n".join(m["content"] for m in messages if m["role"] == "system")
        user = "\n".join(m["content"] for m in messages if m["role"] == "user")
        if system.startswith("TASK: classify"):
            m = re.search(r"- id: ([\w.-]+)", user)
            return Completion(json.dumps({"skill_id": m.group(1) if m else "none", "confidence": 0.9}), model=self.model)
        self._exec_calls += 1
        fault = None
        if self.persistent and self.faults:
            fault = self.faults[0]
        elif self._exec_calls <= len(self.faults):
            fault = self.faults[self._exec_calls - 1]
        return self._execute(system, user, fault)

    def stream(self, messages: list[dict], max_tokens: int = 1200) -> Iterator[str]:
        text = self.complete(messages, max_tokens).text
        for i in range(0, len(text), 40):
            yield text[i : i + 40]

    def _execute(self, system: str, user: str, fault: str | None) -> Completion:
        request = _field(user, "Request") or (user.strip().splitlines() or [""])[0][:200]
        m = re.search(r"You are working as: (.+?) \(SkilLab ([\w-]+)/([\w-]+)\)", user + "\n" + system)
        name = m.group(1) if m else "SkilLab assistant"
        steps = []
        sec = _SECTION.search(system)
        if sec:
            steps = [re.sub(r"^\s*\d+\.\s*", "", ln).strip() for ln in sec.group(1).splitlines() if re.match(r"^\s*\d+\.", ln)]
        steps = steps[:4] or ["Restate the goal and the constraints.", "Draft the result.", "Check it against the request."]
        opts = re.findall(r"^- (.+)$", system.split("Suggested next options:")[-1], re.M) if "Suggested next options:" in system else []
        opts = (opts or ["Refine the result.", "Apply it to the next item."])[:3]
        direct = "TASK: direct" in system
        summary = f"Here's a direct answer to: {request}" if direct else f"I used {name} on your request: {request}"
        summary = " ".join(summary.split()[:30]).rstrip(".") + "."
        body = "\n".join(f"{i}. {s}" for i, s in enumerate(steps, 1))
        response = (f"## {name}\n\n**Request:** {request}\n\n### How I approached it\n{body}\n\n### Result\n"
                    f"A draft for \"{request}\" following the steps above (offline fake model output).")
        out = {"summary": summary, "response": response, "assumptions": ["Produced by the offline fake model."], "next_options": opts}
        if fault == "error":
            raise ProviderError("fake provider: injected failure")
        if fault == "empty":
            return Completion("", model=self.model)
        if fault == "format_loss":
            return Completion(f"Sure! {response}\n\nLet me know what you think.", model=self.model)
        if fault == "drift":
            out["summary"] = "Here are some tips for growing tomatoes on a balcony."
            out["response"] = "## Balcony gardening\n\nWater tomatoes daily, use a deep pot and stake the plants early."
        if fault == "hallucination":
            out["response"] += ("\n\nAccording to https://research.example-institute.org/2023/study, 87% of teams saw "
                                "a 41% gain, and a 2022 survey by Gartner found $3.2M in savings.")
        text = json.dumps(out, ensure_ascii=False)
        if fault == "overflow":
            return Completion(text[: max(20, len(text) // 3)], finish_reason="length", model=self.model)
        return Completion(text, model=self.model)
