import io
import json
import subprocess
import sys

from skillab_router.mcp_server import TOOLS, Server, serve


def run(server, *msgs):
    out = io.StringIO()
    serve(server, io.StringIO("\n".join(json.dumps(m) for m in msgs) + "\n"), out)
    return [json.loads(line) for line in out.getvalue().splitlines()]


def call(server, name, args):
    rep = server.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": args}})
    return rep["result"]


def test_initialize_list_and_notifications(router):
    s = Server(router)
    replies = run(s, {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-03-26"}},
                  {"jsonrpc": "2.0", "method": "notifications/initialized"},
                  {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}, {"jsonrpc": "2.0", "id": 3, "method": "ping"})
    assert [r["id"] for r in replies] == [1, 2, 3]
    assert replies[0]["result"]["protocolVersion"] == "2025-03-26"
    assert {t["name"] for t in replies[1]["result"]["tools"]} == {t["name"] for t in TOOLS} and len(TOOLS) == 13


def test_every_tool_works(router):
    s = Server(router)
    res = json.loads(call(s, "route_request", {"request": "Write a cold email to a new sales lead"})["content"][0]["text"])
    assert res["skill"]["id"] == "cold-email" and res["next_options"]
    txt = call(s, "friday_ask", {"text": "Friday, write a cold email to a new sales lead"})["content"][0]["text"]
    assert txt.startswith("SAY: ") and "OPTIONS: 1." in txt
    amb = json.loads(call(s, "route_request", {"request": "fix this python bug in my function"})["content"][0]["text"])
    done = json.loads(call(s, "resume_session", {"session_id": amb["session_id"], "answer": "2"})["content"][0]["text"])
    assert done["status"] == "ok"
    for name, args in [("classify_intent", {"request": "postmortem"}), ("search_skills", {"query": "kubernetes"}),
                       ("list_skills", {"tier": "sentinel"}), ("get_skill", {"id": "postmortem"}), ("list_healers", {}),
                       ("sentinel_check", {"request": "r", "output": "x"}), ("heal_skill", {"skill_id": "cold-email", "failure": "drift"}),
                       ("sentinel_queue", {}), ("speak", {"text": "# Hi\n- a\n- b"}), ("router_info", {})]:
        r = call(s, name, args)
        assert not r["isError"], (name, r)
        json.loads(r["content"][0]["text"])
    assert json.loads(call(s, "list_skills", {"tier": "sentinel"})["content"][0]["text"])["count"] == 13


def test_tool_errors_and_unknown_method(router):
    s = Server(router)
    assert call(s, "get_skill", {"id": "nope"})["isError"]
    assert call(s, "nope", {})["isError"]
    assert s.handle({"jsonrpc": "2.0", "id": 9, "method": "bogus"})["error"]["code"] == -32601


def test_parse_error_and_batch(router):
    out = io.StringIO()
    batch = [{"jsonrpc": "2.0", "id": 1, "method": "ping"}, {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}]
    serve(Server(router), io.StringIO("not json\n" + json.dumps(batch) + "\n"), out)
    lines = [json.loads(x) for x in out.getvalue().splitlines()]
    assert lines[0]["error"]["code"] == -32700 and [r["id"] for r in lines[1]] == [1, 2]


def test_real_stdio_subprocess():
    msgs = [{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "route_request", "arguments": {"request": "create an incident postmortem"}}}]
    p = subprocess.run([sys.executable, "-m", "skillab_router.mcp_server"], input="\n".join(json.dumps(m) for m in msgs) + "\n",
                       capture_output=True, text=True, timeout=120, encoding="utf-8")
    replies = [json.loads(x) for x in p.stdout.splitlines()]
    assert replies[0]["result"]["serverInfo"]["name"] == "skillab-router"
    assert json.loads(replies[1]["result"]["content"][0]["text"])["skill"]["id"] == "postmortem"
