"""A small graph-plus-state engine with checkpoints and human-in-the-loop interrupts.

It follows the model of langchain-ai/langgraph (MIT): nodes are functions that take the state and return a
partial update, edges (fixed or conditional) pick the next node, a checkpointer saves the state per thread,
and a node can interrupt the run to ask a human, to be resumed later with an answer. This built-in engine has
no dependencies, so the router and its tests work offline; lg_backend.py runs the same nodes on LangGraph.
"""

from __future__ import annotations

import copy
import json
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

END = "__end__"
Node = Callable[[dict[str, Any]], dict[str, Any] | None]


class GraphInterrupt(Exception):  # noqa: N818 - mirrors LangGraph's name
    def __init__(self, payload: dict[str, Any]):
        super().__init__(payload.get("question", "interrupted"))
        self.payload = payload


class GraphError(RuntimeError):
    pass


class MemoryCheckpointer:
    def __init__(self) -> None:
        self._data: dict[str, dict[str, Any]] = {}

    def get(self, thread_id: str) -> dict[str, Any] | None:
        cp = self._data.get(thread_id)
        return copy.deepcopy(cp) if cp else None

    def put(self, thread_id: str, checkpoint: dict[str, Any]) -> None:
        self._data[thread_id] = copy.deepcopy(checkpoint)

    def delete(self, thread_id: str) -> None:
        self._data.pop(thread_id, None)


class FileCheckpointer:
    """One JSON file per thread, so an interrupted conversation survives a restart."""

    def __init__(self, directory: str | Path):
        self.dir = Path(directory)
        self.dir.mkdir(parents=True, exist_ok=True)

    def _path(self, thread_id: str) -> Path:
        safe = "".join(c if c.isalnum() or c in "-_" else "_" for c in thread_id)[:80]
        return self.dir / f"{safe}.json"

    def get(self, thread_id: str) -> dict[str, Any] | None:
        p = self._path(thread_id)
        return json.loads(p.read_text(encoding="utf-8")) if p.is_file() else None

    def put(self, thread_id: str, checkpoint: dict[str, Any]) -> None:
        self._path(thread_id).write_text(json.dumps(checkpoint, ensure_ascii=False), encoding="utf-8")

    def delete(self, thread_id: str) -> None:
        self._path(thread_id).unlink(missing_ok=True)


class StateGraph:
    def __init__(self) -> None:
        self.nodes: dict[str, Node] = {}
        self.edges: dict[str, str] = {}
        self.branches: dict[str, tuple[Callable[[dict[str, Any]], str], dict[str, str] | None]] = {}
        self.entry: str | None = None

    def add_node(self, name: str, fn: Node) -> StateGraph:
        if name in self.nodes or name == END:
            raise GraphError(f"duplicate or reserved node name {name!r}")
        self.nodes[name] = fn
        return self

    def add_edge(self, src: str, dst: str) -> StateGraph:
        self.edges[src] = dst
        return self

    def add_conditional_edges(self, src: str, router: Callable[[dict[str, Any]], str], mapping: dict[str, str] | None = None) -> StateGraph:
        self.branches[src] = (router, mapping)
        return self

    def set_entry_point(self, name: str) -> StateGraph:
        self.entry = name
        return self

    def compile(self, checkpointer: Any = None, max_steps: int = 40) -> CompiledGraph:
        if not self.entry:
            raise GraphError("no entry point")
        for src in list(self.edges) + list(self.branches):
            if src not in self.nodes:
                raise GraphError(f"edge from unknown node {src!r}")
        for dst in self.edges.values():
            if dst != END and dst not in self.nodes:
                raise GraphError(f"edge to unknown node {dst!r}")
        return CompiledGraph(self, checkpointer or MemoryCheckpointer(), max_steps)


class CompiledGraph:
    def __init__(self, graph: StateGraph, checkpointer: Any, max_steps: int):
        self.g, self.checkpointer, self.max_steps = graph, checkpointer, max_steps

    def _next(self, node: str, state: dict[str, Any]) -> str:
        if node in self.g.branches:
            fn, mapping = self.g.branches[node]
            key = fn(state)
            return mapping.get(key, key) if mapping else key
        return self.g.edges.get(node, END)

    def invoke(self, state: dict[str, Any] | None, thread_id: str, resume: Any = None) -> dict[str, Any]:
        """Run to END or to an interrupt. Returns the state with "__status__" set to "done" or "interrupted"."""
        if resume is not None:
            cp = self.checkpointer.get(thread_id)
            if not cp or cp.get("status") != "interrupted":
                raise GraphError(f"nothing to resume for thread {thread_id!r}")
            state, node = cp["state"], cp["node"]
            state["_resume"] = resume
        else:
            state, node = dict(state or {}), self.g.entry
        state.setdefault("_trace", [])
        steps = 0
        while node != END:
            steps += 1
            if steps > self.max_steps:
                raise GraphError(f"step limit {self.max_steps} reached at {node!r}")
            t0 = time.perf_counter()
            try:
                update = self.g.nodes[node](state) or {}
            except GraphInterrupt as gi:
                state["_trace"].append({"node": node, "ms": round((time.perf_counter() - t0) * 1000, 2), "interrupted": True})
                state["__status__"] = "interrupted"
                state["__interrupt__"] = gi.payload
                self.checkpointer.put(thread_id, {"status": "interrupted", "node": node, "state": state, "ts": time.time()})
                return state
            state.update(update)
            state.pop("_resume", None)
            state["_trace"].append({"node": node, "ms": round((time.perf_counter() - t0) * 1000, 2)})
            node = self._next(node, state)
            self.checkpointer.put(thread_id, {"status": "running", "node": node, "state": state, "ts": time.time()})
        state["__status__"] = "done"
        state.pop("__interrupt__", None)
        self.checkpointer.delete(thread_id)
        return state

    def pending(self, thread_id: str) -> dict[str, Any] | None:
        cp = self.checkpointer.get(thread_id)
        return cp["state"].get("__interrupt__") if cp and cp.get("status") == "interrupted" else None

    def mermaid(self) -> str:
        lines = ["graph TD"]
        for s, d in self.g.edges.items():
            lines.append(f"  {s} --> {d if d != END else 'END'}")
        for s, (_fn, mapping) in self.g.branches.items():
            for k, d in (mapping or {}).items():
                lines.append(f"  {s} -- {k} --> {d if d != END else 'END'}")
        return "\n".join(lines)
