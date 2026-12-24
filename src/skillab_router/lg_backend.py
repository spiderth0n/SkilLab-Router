"""Run the router's nodes on LangGraph (optional: pip install "skillab-router[langgraph]").

The node functions, edges and interrupt/resume behaviour are the same as the built-in engine in graph.py; this
backend swaps in langgraph.graph.StateGraph, LangGraph's in-memory checkpointer and langgraph.types.interrupt.
"""

from __future__ import annotations

import time
from typing import Any, TypedDict


class RouterState(TypedDict, total=False):
    request: str
    session_id: str
    context: str
    constraints: list
    inputs: dict
    skill_hint: Any
    clarify: bool
    runtime: Any
    history: str
    last_skill: Any
    last_response: str
    last_result: Any
    intent: dict
    skill_id: Any
    status: Any
    output: Any
    meta_result: Any
    followup: bool
    call: Any
    attempt: Any
    attempts: int
    detections: list
    detections_all: list
    heals: list
    # LangGraph keeps only the keys declared here; without this one the MalSkill block was dropped
    # between prepare and execute, and a blocked skill ran anyway.
    malskill_block: Any
    result: Any
    _trace: list


class LangGraphEngine:
    def __init__(self, router: Any):
        from langgraph.checkpoint.memory import InMemorySaver
        from langgraph.graph import END, START, StateGraph
        from langgraph.types import interrupt

        self.router = router
        self._pending: dict[str, dict[str, Any]] = {}
        g = StateGraph(RouterState)

        def wrap(name: str, fn):
            def node(state: dict[str, Any]) -> dict[str, Any]:
                t0 = time.perf_counter()
                update = fn(dict(state)) or {}
                update["_trace"] = list(state.get("_trace") or []) + [{"node": name, "ms": round((time.perf_counter() - t0) * 1000, 2)}]
                return update
            return node

        def clarify(state: dict[str, Any]) -> dict[str, Any]:
            answer = interrupt(router.clarify_payload(state))
            return router.clarify_apply(dict(state), answer)

        for name in ("intake", "classify", "meta", "prepare", "execute", "check", "heal", "respond"):
            g.add_node(name, wrap(name, getattr(router, f"node_{name}")))
        g.add_node("clarify", wrap("clarify", clarify))
        g.add_edge(START, "intake")
        g.add_edge("intake", "classify")
        g.add_conditional_edges("classify", router.after_classify, {"meta": "meta", "clarify": "clarify", "prepare": "prepare"})
        g.add_conditional_edges("meta", router.after_meta, {"prepare": "prepare", "respond": "respond"})
        g.add_conditional_edges("clarify", router.after_clarify, {"prepare": "prepare", "respond": "respond"})
        g.add_edge("prepare", "execute")
        g.add_edge("execute", "check")
        g.add_conditional_edges("check", router.after_check, {"heal": "heal", "respond": "respond"})
        g.add_edge("heal", "execute")
        g.add_edge("respond", END)
        self.app = g.compile(checkpointer=InMemorySaver())

    def invoke(self, state: dict[str, Any] | None, thread_id: str, resume: Any = None) -> dict[str, Any]:
        from langgraph.types import Command

        cfg = {"configurable": {"thread_id": thread_id}, "recursion_limit": 40}
        if resume is not None:
            if thread_id not in self._pending:
                from .graph import GraphError

                raise GraphError(f"nothing to resume for thread {thread_id!r}")
            out = dict(self.app.invoke(Command(resume=resume), cfg))
        else:
            state = {**(state or {}), "_trace": []}
            out = dict(self.app.invoke(state, cfg))
        intr = out.pop("__interrupt__", None)
        if intr:
            payload = intr[0].value
            out["__status__"], out["__interrupt__"] = "interrupted", payload
            self._pending[thread_id] = payload
        else:
            out["__status__"] = "done"
            self._pending.pop(thread_id, None)
        return out

    def pending(self, thread_id: str) -> dict[str, Any] | None:
        return self._pending.get(thread_id)
