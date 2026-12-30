import importlib.util

import pytest

from skillab_router import Router, RouterConfig
from skillab_router.catalog import CatalogError
from skillab_router.providers import FakeProvider

ENGINES = ["builtin"] + (["langgraph"] if importlib.util.find_spec("langgraph") else [])
UNIT = "Write unit tests for my Python payment module"


@pytest.fixture(params=ENGINES)
def engine_router(request, catalog):
    return Router(RouterConfig(engine=request.param), catalog=catalog)


def test_route_ok_and_conversational(engine_router):
    res = engine_router.route("Write a cold email to a new sales lead")
    assert res.status == "ok" and res.skill["id"] == "cold-email"
    assert res.next_options and "You can say:" in res.speech
    assert res.output["summary"] and "Cold Email" in res.display
    assert [t["node"] for t in res.trace] == ["intake", "classify", "prepare", "execute", "check", "respond"]
    assert res.engine == engine_router.engine_name
    assert res.skill["url"].endswith("skills/handy/sales/cold-email")


def test_follow_up_reuses_skill_and_context(engine_router):
    first = engine_router.route("Write a cold email to a new sales lead")
    second = engine_router.route("make it shorter", session_id=first.session_id)
    assert second.skill["id"] == "cold-email" and second.intent["action"] == "followup"
    sent = engine_router.provider.calls[-1][1]["content"]
    assert "Your previous answer" in sent and "Earlier in this conversation" in sent


def test_follow_up_without_history_is_classified(engine_router):
    assert engine_router.route("make it shorter").intent["kind"] in ("none", "skill")


@pytest.mark.parametrize("text,status", [("what can you do", "meta"), ("list coding skills", "meta"), ("hello", "meta"),
                                         ("list the healers", "meta"), ("list skills", "meta"), ("cancel", "cancelled")])
def test_meta_turns(engine_router, text, status):
    res = engine_router.route(text)
    assert res.status == status and res.next_options and res.speech


def test_repeat(engine_router):
    first = engine_router.route("Write a cold email to a new sales lead")
    again = engine_router.route("say that again", session_id=first.session_id)
    assert again.speech == first.speech and again.status == "meta"
    assert "nothing to repeat" in engine_router.route("repeat").speech.lower()


@pytest.mark.parametrize("answer,pick", [("the second one", 1), ("1", 0), ("yes", 0), ("third", 2)])
def test_clarify_interrupt_and_resume(engine_router, answer, pick):
    res = engine_router.route("fix this python bug in my function")
    assert res.status == "needs_input" and len(res.interrupt["choices"]) == 3
    assert engine_router.pending(res.session_id)
    expected = res.interrupt["choices"][pick]["id"]
    done = engine_router.resume(res.session_id, answer)
    assert done.status == "ok" and done.skill["id"] == expected
    assert engine_router.pending(res.session_id) is None


def test_clarify_by_name_and_cancel(engine_router):
    res = engine_router.route("fix this python bug in my function")
    name = res.interrupt["choices"][1]["name"]
    assert engine_router.resume(res.session_id, f"use {name}").skill["id"] == res.interrupt["choices"][1]["id"]
    res = engine_router.route("fix this python bug in my function")
    assert engine_router.resume(res.session_id, "never mind").status == "cancelled"


def test_no_clarify_flag(engine_router):
    assert engine_router.route("fix this python bug in my function", clarify=False).status == "ok"


@pytest.mark.parametrize("fault,cls", [("drift", "drift"), ("format_loss", "format_loss"), ("hallucination", "hallucination"),
                                       ("overflow", "context_overflow"), ("error", "unclassified"), ("empty", "unclassified")])
def test_sentinel_heals_each_class(catalog, fault, cls):
    for engine in ENGINES:
        r = Router(RouterConfig(engine=engine), catalog=catalog, provider=FakeProvider(faults=[fault]))
        res = r.route(UNIT, clarify=False)
        assert res.status == "healed", (engine, res.status)
        heal = res.sentinel["heals"][0]
        assert heal["cls"] == cls and heal["healer"]["available"]
        expected = "self-expanding-healer" if cls == "unclassified" else f"{cls.replace('_', '-')}-healer-coding"
        assert heal["healer"]["id"] == expected and "never auto-applied" in heal["proposal"]
        assert res.sentinel["attempts"] == 2 and not res.sentinel["unresolved"]


def test_unresolved_failure_degrades_gracefully(catalog):
    r = Router(RouterConfig(max_heal_attempts=1), catalog=catalog, provider=FakeProvider(faults=["format_loss"], persistent=True))
    res = r.route(UNIT, clarify=False)
    assert res.status == "degraded" and res.sentinel["attempts"] == 2 and res.notes
    assert res.next_options[0].startswith("Ask Format loss Healer") or "propose a fix" in res.next_options[0]


def test_unclassified_failures_are_queued(catalog):
    r = Router(RouterConfig(), catalog=catalog, provider=FakeProvider(faults=["error"], persistent=True))
    r.route(UNIT, clarify=False)
    r.route(UNIT, clarify=False)
    assert len(r.sentinel.queue.items) >= 2 and r.sentinel.queue.clusters(2)


def test_sentinel_can_be_disabled(catalog):
    r = Router(RouterConfig(sentinel=False), catalog=catalog, provider=FakeProvider(faults=["drift"]))
    res = r.route(UNIT, clarify=False)
    assert res.status == "ok" and not res.sentinel["heals"]


def test_context_overflow_preflight(router):
    res = router.route("summarise my meeting notes", context="notes " * 20000, clarify=False)
    assert res.sentinel["heals"][0]["cls"] == "context_overflow" and res.status == "healed"


def test_no_skill_direct_answer(router):
    res = router.route("what is the capital of France")
    assert res.status == "no_skill" and res.skill is None and res.notes


def test_explicit_skill_and_bad_skill(router):
    assert router.route("anything", skill="postmortem").skill["id"] == "postmortem"
    with pytest.raises(CatalogError):
        router.route("anything", skill="does-not-exist")


def test_heal_runs_the_matching_healer(router):
    res = router.heal("cold-email", "the reply ignored the constraint and drifted off topic")
    assert res.skill["id"] == "drift-healer-handy" and res.status in ("ok", "healed")
    assert router.heal("kubernetes-specialist", "returns invalid json", failure_class=None).skill["id"] == "format-loss-healer-coding"


def test_check_output(router):
    bad = router.check_output("write a cold email to a lead", "According to https://fake.example/x 90% of leads and $5M more")
    assert not bad["ok"] and any(d["cls"] == "hallucination" for d in bad["detections"])
    good = router.check_output("cold email lead", '{"summary": "A cold email for the lead.", "response": "cold email lead", "next_options": ["x"]}')
    assert good["ok"]


def test_sessions_persist_across_instances(catalog, tmp_path):
    cfg = RouterConfig(persist_sessions=True, state_dir=tmp_path)
    first = Router(cfg, catalog=catalog).route("Write a cold email to a new sales lead", session_id="s1")
    again = Router(cfg, catalog=catalog).route("make it shorter", session_id="s1")
    assert first.skill["id"] == again.skill["id"] == "cold-email"
    ask = Router(cfg, catalog=catalog).route("fix this python bug in my function", session_id="s2")
    assert Router(cfg, catalog=catalog).resume("s2", "2").status == "ok" and ask.status == "needs_input"


def test_info_and_search(router, bundled_snapshot):
    info = router.info()
    assert info["catalog"]["total"] == len(bundled_snapshot["skills"]) and info["provider"]["offline"]
    assert router.search("postmortem")[0]["id"] == "postmortem"
    assert router.get_skill("postmortem")["id"] == "postmortem"


def test_engine_auto(catalog):
    r = Router(RouterConfig(engine="auto"), catalog=catalog)
    assert r.engine_name in ("builtin", "langgraph")
