"""End-to-end and unit tests for Gemini Local Workspace & Skill Bridge MCP Server."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from server import build_server


MOCK_DOWNSTREAM_MCP = r'''
import json, sys

for line in sys.stdin:
    line = line.strip()
    if not line:
        continue
    msg = json.loads(line)
    req_id = msg.get("id")
    if req_id is None:
        continue
    method = msg.get("method")
    if method == "initialize":
        resp = {"jsonrpc": "2.0", "id": req_id, "result": {"protocolVersion": "2024-11-05", "capabilities": {"tools": {}}, "serverInfo": {"name": "mock-codegraph", "version": "0.1"}}}
    elif method == "tools/list":
        resp = {"jsonrpc": "2.0", "id": req_id, "result": {"tools": [{"name": "cg_callers", "description": "Find callers", "inputSchema": {"type": "object", "properties": {"symbol": {"type": "string"}}}}]}}
    elif method == "tools/call":
        sym = msg.get("params", {}).get("arguments", {}).get("symbol", "")
        resp = {"jsonrpc": "2.0", "id": req_id, "result": {"content": [{"type": "text", "text": f"callers of {sym}: main.py:10"}], "isError": False}}
    else:
        resp = {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32601, "message": "not found"}}
    sys.stdout.write(json.dumps(resp) + "\n")
    sys.stdout.flush()
'''


class TestGeminiLocalMCP(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.ws = Path(self.tmpdir.name) / "sample_repo"
        self.ws.mkdir(parents=True)

        # Sample AGENTS.md + source files
        (self.ws / "AGENTS.md").write_text("# Project Rules\nAlways run pytest before committing.\n", encoding="utf-8")
        (self.ws / "app.py").write_text(
            "def greet(name):\n    return f'Hello, {name}!'\n\nprint(greet('World'))\n",
            encoding="utf-8",
        )
        # Sample skills: codegraph & rea
        cg_dir = self.ws / ".agents" / "skills" / "codegraph"
        (cg_dir / "scripts").mkdir(parents=True)
        (cg_dir / "SKILL.md").write_text(
            "---\nname: codegraph\ndescription: Index repo and query symbol callers\n---\n# CodeGraph\nRun `codegraph query <sym>`.\n",
            encoding="utf-8",
        )
        (cg_dir / "scripts" / "mock_cli.py").write_text(
            "import sys\nprint('MOCK_CG_CLI:' + ' '.join(sys.argv[1:]))\n",
            encoding="utf-8",
        )

        rea_dir = self.ws / ".agents" / "skills" / "reverse-engineer-anything"
        rea_dir.mkdir(parents=True)
        (rea_dir / "SKILL.md").write_text(
            "---\nname: rea\ndescription: Reverse engineer binaries with REA\n---\n# REA\nUse `rea analyze`.\n",
            encoding="utf-8",
        )

        # Mock downstream MCP server + .mcp.json
        self.mock_mcp_script = self.ws / "mock_downstream_mcp.py"
        self.mock_mcp_script.write_text(MOCK_DOWNSTREAM_MCP, encoding="utf-8")
        (self.ws / ".mcp.json").write_text(
            json.dumps(
                {
                    "mcpServers": {
                        "codegraph": {
                            "command": sys.executable,
                            "args": [str(self.mock_mcp_script)],
                        }
                    }
                }
            ),
            encoding="utf-8",
        )

        self.server, self.workspace, self.skills, self.bridge = build_server(
            allowed_roots=[self.tmpdir.name]
        )

    def tearDown(self) -> None:
        self.bridge.close_sessions()
        self.tmpdir.cleanup()

    def _call_tool(self, name: str, arguments: dict | None = None) -> tuple[bool, str]:
        resp = self.server.handle_message(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": name, "arguments": arguments or {}},
            }
        )
        assert resp is not None
        res = resp["result"]
        return res["isError"], res["content"][0]["text"]

    def test_workspace_read_search_edit_and_path_guard(self) -> None:
        is_err, text = self._call_tool("set_workspace", {"path": str(self.ws)})
        self.assertFalse(is_err, text)
        data = json.loads(text)
        self.assertIn("codegraph", data["skills_found"])
        self.assertEqual(data["agent_instructions"][0]["path"], "AGENTS.md")
        self.assertIn("Always run pytest", data["agent_instructions"][0]["content"])
        self.assertIn("rea", data["skills_found"])
        self.assertIn("codegraph", data["project_mcp_servers"])

        is_err, text = self._call_tool("read_file", {"path": "app.py"})
        self.assertFalse(is_err)
        self.assertIn("1: def greet(name):", json.loads(text)["content"])

        is_err, text = self._call_tool("search_code", {"query": "greet"})
        self.assertFalse(is_err)
        self.assertGreaterEqual(json.loads(text)["count"], 2)

        is_err, text = self._call_tool(
            "edit_file",
            {"path": "app.py", "old_text": "Hello", "new_text": "Xin chao"},
        )
        self.assertFalse(is_err, text)
        self.assertIn("+    return f'Xin chao, {name}!'", json.loads(text)["diff"])

        # Path traversal must be blocked
        is_err, text = self._call_tool("read_file", {"path": "../../etc/passwd"})
        self.assertTrue(is_err)
        self.assertIn("outside workspace", text)

    def test_skills_discovery_reading_and_terminal_fallback(self) -> None:
        self._call_tool("set_workspace", {"path": str(self.ws)})

        is_err, text = self._call_tool("read_skill", {"skill_name": "rea"})
        self.assertFalse(is_err, text)
        self.assertIn("Reverse engineer binaries", json.loads(text)["content"])

        # Bundled script fallback via invoke_skill_cli
        is_err, text = self._call_tool(
            "invoke_skill_cli",
            {"skill_name": "codegraph", "args": "mock_cli.py greet"},
        )
        self.assertFalse(is_err, text)
        self.assertIn("MOCK_CG_CLI:greet", json.loads(text)["stdout"])

        # Terminal command execution in workspace
        is_err, text = self._call_tool(
            "run_terminal_command", {"command": f"{sys.executable} app.py"}
        )
        self.assertFalse(is_err, text)
        self.assertIn("Hello, World!", json.loads(text)["stdout"])

        # Dangerous command must be blocked
        is_err, text = self._call_tool(
            "run_terminal_command", {"command": "rm -rf /"}
        )
        self.assertTrue(is_err)
        self.assertIn("Blocked", text)

    def test_downstream_mcp_bridge(self) -> None:
        self._call_tool("set_workspace", {"path": str(self.ws)})

        is_err, text = self._call_tool(
            "list_downstream_mcp_tools", {"server_name": "codegraph"}
        )
        self.assertFalse(is_err, text)
        tools = json.loads(text)["tools"]
        self.assertEqual(tools[0]["name"], "cg_callers")

        is_err, text = self._call_tool(
            "call_downstream_mcp_tool",
            {
                "server_name": "codegraph",
                "tool_name": "cg_callers",
                "arguments": {"symbol": "greet"},
            },
        )
        self.assertFalse(is_err, text)
        result_text = json.loads(text)["result"]["content"][0]["text"]
        self.assertIn("callers of greet: main.py:10", result_text)

    def test_stdio_end_to_end(self) -> None:
        proc = subprocess.Popen(
            [sys.executable, str(ROOT / "server.py"), "--workspace", str(self.ws)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        try:
            assert proc.stdin and proc.stdout
            requests = [
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {"protocolVersion": "2025-03-26"},
                },
                {"jsonrpc": "2.0", "method": "notifications/initialized"},
                {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
                {"jsonrpc": "2.0", "id": 3, "method": "resources/list", "params": {}},
            ]
            for req in requests:
                proc.stdin.write(json.dumps(req) + "\n")
            proc.stdin.flush()

            r1 = json.loads(proc.stdout.readline())
            r2 = json.loads(proc.stdout.readline())
            r3 = json.loads(proc.stdout.readline())

            self.assertEqual(r1["id"], 1)
            self.assertEqual(r1["result"]["serverInfo"]["name"], "gemini-local-workspace")
            self.assertEqual(r2["id"], 2)
            tool_names = {t["name"] for t in r2["result"]["tools"]}
            self.assertIn("set_workspace", tool_names)
            self.assertIn("edit_file", tool_names)
            self.assertIn("call_downstream_mcp_tool", tool_names)
            self.assertEqual(r3["id"], 3)
            uris = {r["uri"] for r in r3["result"]["resources"]}
            self.assertIn("workspace://instructions/AGENTS.md", uris)
            self.assertIn("skill://codegraph", uris)
            self.assertIn("skill://rea", uris)
        finally:
            proc.terminate()
            proc.wait(timeout=5)

    def test_http_transport_end_to_end(self) -> None:
        port = 18765
        proc = subprocess.Popen(
            [
                sys.executable,
                str(ROOT / "server.py"),
                "--transport",
                "http",
                "--host",
                "127.0.0.1",
                "--port",
                str(port),
                "--workspace",
                str(self.ws),
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        try:
            # Wait briefly for HTTP server to bind
            for _ in range(25):
                try:
                    with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=1) as resp:
                        if resp.status == 200:
                            break
                except Exception:
                    time.sleep(0.1)

            req = urllib.request.Request(
                f"http://127.0.0.1:{port}/mcp",
                data=json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "id": 10,
                        "method": "initialize",
                        "params": {"protocolVersion": "2025-03-26"},
                    }
                ).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=5) as resp:
                self.assertEqual(resp.status, 200)
                self.assertTrue(resp.headers.get("Mcp-Session-Id"))
                payload = json.loads(resp.read().decode("utf-8"))
                self.assertEqual(payload["id"], 10)
                self.assertEqual(
                    payload["result"]["serverInfo"]["name"], "gemini-local-workspace"
                )
        finally:
            proc.terminate()
            proc.wait(timeout=5)


if __name__ == "__main__":
    unittest.main()
