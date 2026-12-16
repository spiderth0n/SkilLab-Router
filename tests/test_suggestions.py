"""A picked suggestion (clicked, typed, or chosen by number) is acted on directly and never classified."""

import pytest
from fastapi.testclient import TestClient

from skillab_router.api import create_app

REFINE = "Refine the result (shorter, more detailed, different tone or format)."


class Spy:
    def __init__(self, router):
        self.calls = []
        self.orig = router.classifier.classify
        router.classifier.classify = self

    def __call__(self, *a, **k):
        self.calls.append(a[0] if a else k.get("text"))
        return self.orig(*a, **k)


def start(router, prompt="Plan my meals for the week"):
    first = router.route(prompt)
    assert REFINE in first.next_options
    return first


def check_refined(res, spy, previous_skill):
    assert res.skill and res.skill["id"] == previous_skill, res.to_dict()
    assert res.skill["id"] != "backlog-grooming"
    assert spy.calls == [], spy.calls
    assert res.intent.get("suggestion") == "refine"


def test_refine_suggestion_clicked_as_text(router):
    first = start(router)
    spy = Spy(router)
    res = router.route(REFINE, session_id=first.session_id)
    check_refined(res, spy, first.skill["id"])


def test_refine_suggestion_picked_by_number(router):
    first = start(router)
    n = first.next_options.index(REFINE) + 1
    spy = Spy(router)
    res = router.route(str(n), session_id=first.session_id)
    check_refined(res, spy, first.skill["id"])
    assert res.request == REFINE


def test_refine_suggestion_over_http_route_and_chat_page(router):
    c = TestClient(create_app(router, token=""))
    spy = Spy(router)
    for pick in ("click", "number"):
        first = c.post("/v1/route", json={"request": "Write a cold email to a new sales lead"}).json()
        sid = first["session_id"]
        sent = REFINE if pick == "click" else str(first["next_options"].index(REFINE) + 1)
        spy.calls.clear()
        res = c.post("/v1/route", json={"request": sent, "session_id": sid}).json()
        assert res["skill"]["id"] == "cold-email" and res["skill"]["id"] != "backlog-grooming"
        assert spy.calls == []
    # the /app/ chat page sends a clicked chip as its text and a typed number as the number; both land on /v1/route
    page = c.get("/app/app.js").text
    assert "b.onclick = () => send(o)" in page and "lastOptions[n - 1]" in page


def test_refine_suggestion_on_resume_path(router):
    ask = router.route("fix this python bug in my function")
    assert ask.status == "needs_input"
    done = router.resume(ask.session_id, "1")
    assert REFINE in done.next_options
    spy = Spy(router)
    res = router.route(REFINE, session_id=ask.session_id)
    check_refined(res, spy, done.skill["id"])


def test_pending_choice_clicked_by_name_via_route(router):
    ask = router.route("fix this python bug in my function")
    spy = Spy(router)
    res = router.route("Debugger", session_id=ask.session_id)
    assert res.skill["id"] == "debugger" and spy.calls == []


@pytest.mark.parametrize("prompt", ["Write a cold email to a new sales lead"])
def test_other_suggestions_are_not_classified(router, prompt):
    first = router.route(prompt)
    sid = first.session_id
    spy = Spy(router)
    alt = next(o for o in first.next_options if o.startswith("Use ") and o.endswith(" instead."))
    res = router.route(alt, session_id=sid)
    assert spy.calls == [] and res.skill["id"] != "backlog-grooming"
    first = router.route(prompt)
    spy.calls.clear()
    res = router.route("Apply the same approach to the next item.", session_id=first.session_id)
    assert spy.calls == [] and res.status == "meta"
    nxt = router.route("a launch note for partners", session_id=first.session_id)
    assert spy.calls == [] and nxt.skill["id"] == first.skill["id"]
