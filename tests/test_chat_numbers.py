"""Typing a number in chat picks the matching suggestion from the previous reply instead of routing it."""

from fastapi.testclient import TestClient

from skillab_router.api import create_app


def client(router):
    return TestClient(create_app(router, token=""))


def test_number_selects_previous_suggestion(router):
    c = client(router)
    first = c.post("/v1/route", json={"request": "Plan my meals for the week"}).json()
    sid, opts = first["session_id"], first["next_options"]
    picked = c.post("/v1/route", json={"request": "1", "session_id": sid}).json()
    direct = c.post("/v1/route", json={"request": opts[0], "session_id": sid}).json()
    assert picked["request"] == opts[0]
    assert (picked.get("skill") or {}).get("id") == (direct.get("skill") or {}).get("id")
    assert picked["status"] == direct["status"]
    assert (picked.get("skill") or {}).get("id") != "backlog-grooming"


def test_out_of_range_number_gets_friendly_prompt(router):
    c = client(router)
    first = c.post("/v1/route", json={"request": "Plan my meals for the week"}).json()
    sid, opts = first["session_id"], first["next_options"]
    res = c.post("/v1/route", json={"request": "9", "session_id": sid}).json()
    assert res["status"] == "meta" and res["skill"] is None
    assert "no option 9" in res["display"] and res["next_options"] == opts
    # the session is unchanged: "2" still maps to the original second suggestion
    again = c.post("/v1/route", json={"request": "2", "session_id": sid}).json()
    assert again["request"] == opts[1]


def test_number_without_suggestions_is_not_routed(router):
    res = client(router).post("/v1/route", json={"request": "1"}).json()
    assert res["status"] == "meta" and res["skill"] is None
    assert "no numbered suggestions" in res["display"]


def test_pending_choice_numbers(router):
    c = client(router)
    ask = c.post("/v1/route", json={"request": "fix this python bug in my function"}).json()
    assert ask["status"] == "needs_input"
    sid = ask["session_id"]
    bad = c.post(f"/v1/sessions/{sid}/resume", json={"answer": "9"}).json()
    assert bad["status"] == "needs_input" and "no option 9" in bad["display"]
    ok = c.post("/v1/route", json={"request": "2", "session_id": sid}).json()
    assert ok["status"] in ("ok", "healed", "degraded")
    assert ok["skill"]["id"] == ask["candidates"][1]["id"]


def test_chat_page_maps_numbers_to_suggestions():
    from importlib import resources
    js = resources.files("skillab_router").joinpath("web/app.js").read_text(encoding="utf-8")
    assert "lastOptions" in js and "lastOptions[n - 1]" in js
