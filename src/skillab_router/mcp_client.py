"""A minimal stdio MCP client (newline-delimited JSON-RPC), used to read the SkilLab-SKILLS MCP server."""

from __future__ import annotations

import json
import subprocess
from typing import Any


class MCPError(RuntimeError):
    pass


class StdioMCPClient:
    def __init__(self, command: list[str], cwd: str | None = None, timeout: float = 60.0):
        self.proc = subprocess.Popen(  # noqa: S603 - command comes from configuration
            command, cwd=cwd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            text=True, encoding="utf-8", bufsize=1,
        )
        self._id = 0
        self.timeout = timeout
        self.request("initialize", {"protocolVersion": "2025-03-26", "capabilities": {},
                                    "clientInfo": {"name": "skillab-router", "version": "0.1.0"}})
        self.notify("notifications/initialized")

    def notify(self, method: str, params: dict | None = None) -> None:
        assert self.proc.stdin is not None
        self.proc.stdin.write(json.dumps({"jsonrpc": "2.0", "method": method, "params": params or {}}) + "\n")
        self.proc.stdin.flush()

    def request(self, method: str, params: dict | None = None) -> Any:
        assert self.proc.stdin is not None and self.proc.stdout is not None
        self._id += 1
        rid = self._id
        self.proc.stdin.write(json.dumps({"jsonrpc": "2.0", "id": rid, "method": method, "params": params or {}}) + "\n")
        self.proc.stdin.flush()
        while True:
            line = self.proc.stdout.readline()
            if not line:
                raise MCPError(f"MCP server closed the stream during {method}")
            line = line.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except json.JSONDecodeError:
                continue
            if msg.get("id") != rid:
                continue
            if "error" in msg:
                raise MCPError(msg["error"].get("message", "MCP error"))
            return msg.get("result")

    def call_json(self, tool: str, arguments: dict) -> dict:
        result = self.request("tools/call", {"name": tool, "arguments": arguments}) or {}
        text = "".join(p.get("text", "") for p in result.get("content", []) if isinstance(p, dict))
        if result.get("isError"):
            raise MCPError(text)
        try:
            return json.loads(text)
        except json.JSONDecodeError as exc:
            raise MCPError(f"{tool} returned non-JSON text") from exc

    def close(self) -> None:
        try:
            if self.proc.stdin:
                self.proc.stdin.close()
            self.proc.wait(timeout=5)
        except Exception:  # noqa: BLE001
            self.proc.kill()
