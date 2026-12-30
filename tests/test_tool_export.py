import copy
import json
from pathlib import Path

from fastapi.testclient import TestClient
from typer.testing import CliRunner

from skillab_router import cli, mcp_server
from skillab_router.api import create_app
from skillab_router.tool_export import export_tools

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "tools.manifest.json"


def live():
    return mcp_server.Server().handle({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})["result"]["tools"]


def definitions(data):
    return [{k: v for k, v in t.items() if k != "parity"} for t in data["tools"]]


def test_committed_manifest_matches_live_registry():
    data = json.loads(MANIFEST.read_text(encoding="utf-8"))
    current = export_tools()
    assert data == current, "tools.manifest.json is stale; run: skillab-router tools --write tools.manifest.json"
    assert definitions(data) == live()
    assert data["count"] == len(live())


def test_export_follows_registry_changes(monkeypatch):
    tools = copy.deepcopy(mcp_server.TOOLS)
    removed = tools.pop()["name"]
    tools[0]["description"] = "Changed description"
    tools.append({"name": "new_dynamic_tool", "description": "A new tool", "inputSchema": {"type": "object", "properties": {}}})
    monkeypatch.setattr(mcp_server, "TOOLS", tools)
    data = export_tools()
    assert definitions(data) == tools
    names = {t["name"] for t in data["tools"]}
    assert removed not in names
    new = data["tools"][-1]
    assert new["parity"]["http"] == {"mcp": "POST /mcp", "dedicated": []}
    assert new["parity"]["cli"]["mcp"] == "skillab-router mcp --once new_dynamic_tool --args JSON"
    data["tools"][0]["description"] = "Mutated export"
    assert tools[0]["description"] == "Changed description"


def test_cli_exports_writes_and_checks(tmp_path):
    runner = CliRunner()
    result = runner.invoke(cli.app, ["tools", "--json"])
    assert result.exit_code == 0, result.output
    assert json.loads(result.output) == export_tools()

    path = tmp_path / "tools.manifest.json"
    assert runner.invoke(cli.app, ["tools", "--write", str(path)]).exit_code == 0
    assert path.read_bytes() == MANIFEST.read_bytes().replace(b"\r\n", b"\n")
    assert runner.invoke(cli.app, ["tools", "--check", str(path)]).exit_code == 0
    path.write_text("{}\n", encoding="utf-8")
    assert runner.invoke(cli.app, ["tools", "--check", str(path)]).exit_code == 1
    assert runner.invoke(cli.app, ["tools", "--check", str(tmp_path / "missing.json")]).exit_code == 1
    text = runner.invoke(cli.app, ["tools"])
    assert text.exit_code == 0
    assert all(t["name"] in text.output for t in live())


def test_parity_doors_are_registered_and_http_lists_same_tools(monkeypatch):
    import typer

    app = create_app(router=object(), token="inspection-only")
    routes = {f"{method} {r.path}" for r in app.routes for method in (getattr(r, "methods", None) or [])}
    commands = typer.main.get_command(cli.app).commands

    class RouterStub:
        def info(self):
            return {"ok": True}

    with TestClient(app) as client:
        # The HTTP endpoint also uses the server's own registry.
        response = client.post("/mcp", headers={"Authorization": "Bearer inspection-only"},
                               json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
        assert response.status_code == 200
        assert definitions(export_tools()) == response.json()["result"]["tools"]

    for tool in export_tools()["tools"]:
        http, command = tool["parity"]["http"], tool["parity"]["cli"]
        assert http["mcp"] in routes
        assert set(http["dedicated"]) <= routes
        assert command["mcp"]
        for door in command["dedicated"]:
            assert door.removeprefix("skillab-router ") in commands

    calls = []
    monkeypatch.setattr(mcp_server.Server, "call", lambda self, name, args: calls.append((name, args)) or {"ok": True})
    monkeypatch.setattr(cli, "router", lambda: RouterStub())
    result = CliRunner().invoke(cli.app, ["mcp", "--once", live()[0]["name"], "--args", "{}"])
    assert result.exit_code == 0, result.output
    assert calls == [(live()[0]["name"], {})]


def test_manifest_check_accepts_windows_line_endings(tmp_path):
    from skillab_router.tool_export import matches, render

    data = export_tools()
    path = tmp_path / "tools.manifest.json"
    path.write_bytes(render(data).replace(chr(10), chr(13) + chr(10)).encode("utf-8"))
    assert matches(path, data)
    path.write_bytes(b"{}")
    assert not matches(path, data)
