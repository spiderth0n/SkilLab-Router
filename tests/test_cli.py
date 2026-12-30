import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from skillab_router import cli

ROOT = Path(__file__).resolve().parents[1]
runner = CliRunner()


@pytest.fixture(autouse=True)
def fresh():
    cli._router.clear()
    cli._opts.clear()
    yield
    cli._router.clear()
    cli._opts.clear()


def ok(*args):
    res = runner.invoke(cli.app, list(args))
    assert res.exit_code == 0, res.output
    return res.output


def test_route_text_json_and_speech():
    assert "Next options:" in ok("route", "Write", "a", "cold", "email", "to", "a", "new", "sales", "lead")
    data = json.loads(ok("route", "--json", "create an incident postmortem"))
    assert data["skill"]["id"] == "postmortem"
    assert "You can say" in ok("route", "--speech", "create an incident postmortem")


def test_global_provider_option_enables_healing():
    data = json.loads(ok("--provider", "fake:drift", "route", "--json", "--no-clarify", "Write unit tests for my Python payment module"))
    assert data["status"] == "healed"


def test_classify_skills_show_healers():
    assert "postmortem" in ok("classify", "create", "an", "incident", "postmortem")
    assert json.loads(ok("classify", "--json", "postmortem"))["skill_id"] == "postmortem"
    assert "kubernetes" in ok("skills", "kubernetes")
    assert len(json.loads(ok("skills", "--tier", "sentinel", "--limit", "100", "--json"))) == 29
    assert "Postmortem" in ok("show", "postmortem")
    assert "self-expanding-healer" in ok("healers")


def test_check_heal_queue_speak():
    assert json.loads(ok("check", "cold email", "see https://made.up/x and 40% and $1M"))["ok"] is False
    assert "drift-healer-handy" in ok("heal", "cold-email", "drifted", "off", "topic")
    assert json.loads(ok("queue"))["total"] == 0
    assert ok("speak", "**Hello**", "world").strip() == "Hello world"


def test_ved_commands():
    assert ok("ved", "Ved,", "create", "an", "incident", "postmortem").startswith("SAY: ")
    assert "[tools.mcp]" in ok("ved-config")
    entry = json.loads(ok("ved-config", "--mode", "http", "--json", "--token", "t"))[0]
    assert entry == {"name": "skillab-router", "url": "http://localhost:8788/mcp", "token": "t"}


def test_mcp_once_graph_info_version_demo(default_catalog_total):
    assert json.loads(ok("mcp", "--once", "router_info"))["catalog"]["total"] == default_catalog_total
    assert "classify -- clarify --> clarify" in ok("graph")
    assert json.loads(ok("info"))["engine"] in ("builtin", "langgraph")
    assert ok("version").strip()
    out = ok("demo")
    assert "healed drift with drift-healer-coding" in out


def test_harness_command():
    paths = sorted(str(p) for p in (ROOT / "examples" / "scenarios").glob("*.yaml"))
    assert paths
    assert "PASS" in ok("harness", *paths)


def test_resume_command():
    data = json.loads(ok("route", "--json", "fix this python bug in my function"))
    assert data["status"] == "needs_input"
    assert "[ok]" in ok("resume", data["session_id"], "2")
