import pytest

from skillab_router.graph import END, FileCheckpointer, GraphError, GraphInterrupt, MemoryCheckpointer, StateGraph


def build(checkpointer=None):
    g = StateGraph()
    g.add_node("a", lambda s: {"n": s.get("n", 0) + 1})

    def ask(s):
        if "_resume" not in s:
            raise GraphInterrupt({"question": "go on?"})
        return {"answer": s["_resume"]}

    g.add_node("ask", ask)
    g.add_node("b", lambda s: {"n": s["n"] + 10})
    g.set_entry_point("a")
    g.add_conditional_edges("a", lambda s: "ask" if s.get("need") else "b", {"ask": "ask", "b": "b"})
    g.add_edge("ask", "b")
    g.add_edge("b", END)
    return g.compile(checkpointer)


def test_runs_to_end():
    out = build().invoke({}, "t1")
    assert out["__status__"] == "done" and out["n"] == 11
    assert [t["node"] for t in out["_trace"]] == ["a", "b"]


@pytest.mark.parametrize("cp", ["memory", "file"])
def test_interrupt_and_resume(cp, tmp_path):
    checkpointer = MemoryCheckpointer() if cp == "memory" else FileCheckpointer(tmp_path)
    graph = build(checkpointer)
    out = graph.invoke({"need": True}, "t2")
    assert out["__status__"] == "interrupted" and graph.pending("t2") == {"question": "go on?"}
    if cp == "file":
        graph = build(FileCheckpointer(tmp_path))  # survives a restart
    out = graph.invoke(None, "t2", resume="yes")
    assert out["answer"] == "yes" and out["n"] == 11 and graph.pending("t2") is None


def test_resume_without_pending():
    with pytest.raises(GraphError):
        build().invoke(None, "nothing", resume="x")


def test_step_limit_and_validation():
    g = StateGraph()
    g.add_node("loop", lambda s: {})
    g.set_entry_point("loop")
    g.add_edge("loop", "loop")
    with pytest.raises(GraphError):
        g.compile(max_steps=5).invoke({}, "t")
    with pytest.raises(GraphError):
        StateGraph().compile()
    with pytest.raises(GraphError):
        g.add_node("loop", lambda s: {})
    bad = StateGraph().add_node("x", lambda s: {}).set_entry_point("x").add_edge("x", "missing")
    with pytest.raises(GraphError):
        bad.compile()


def test_mermaid():
    assert "a -- ask --> ask" in build().mermaid()
