"""End-to-end and unit tests for Gemini Local Workspace & Skill Bridge MCP Server."""

from __future__ import annotations

import http.client
import json
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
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


def _close_proc(proc: subprocess.Popen) -> None:
    for pipe in (proc.stdin, proc.stdout, proc.stderr):
        try:
            if pipe and not pipe.closed:
                pipe.close()
        except Exception:
            pass
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=2)


class TestGeminiLocalMCP(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.ws = Path(self.tmpdir.name) / "sample_repo"
        self.ws.mkdir(parents=True)

        # Sample AGENTS.md + source files
        (self.ws / "AGENTS.md").write_text(
            "# Project Rules\nAlways run pytest before committing.\n",
            encoding="utf-8",
        )
        (self.ws / "app.py").write_text(
            "def greet(name):\n    return f'Hello, {name}!'\n\nprint(greet('World'))\n",
            encoding="utf-8",
        )
        # CRLF file for line-ending preservation test
        (self.ws / "win_file.txt").write_bytes(b"line1\r\nline2\r\nline3\r\n")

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

        # Multi-edit + CRLF preservation
        is_err, text = self._call_tool(
            "multi_edit_file",
            {
                "path": "win_file.txt",
                "edits": [
                    {"old_text": "line1", "new_text": "FIRST"},
                    {"old_text": "line3", "new_text": "THIRD"},
                ],
            },
        )
        self.assertFalse(is_err, text)
        self.assertEqual(json.loads(text)["line_ending"], "CRLF")
        self.assertEqual(
            (self.ws / "win_file.txt").read_bytes(), b"FIRST\r\nline2\r\nTHIRD\r\n"
        )

        # Path traversal must be blocked
        is_err, text = self._call_tool("read_file", {"path": "../../etc/passwd"})
        self.assertTrue(is_err)
        self.assertIn("outside workspace", text)

    def test_skills_discovery_reading_and_terminal_fallback(self) -> None:
        self._call_tool("set_workspace", {"path": str(self.ws)})

        is_err, text = self._call_tool("read_skill", {"skill_name": "rea"})
        self.assertFalse(is_err, text)
        self.assertIn("Reverse engineer binaries", json.loads(text)["content"])

        # Bundled script fallback via invoke_skill_cli (using a non-PATH skill name)
        custom_dir = self.ws / ".agents" / "skills" / "custom_mock_skill"
        (custom_dir / "scripts").mkdir(parents=True)
        (custom_dir / "SKILL.md").write_text(
            "---\nname: custom_mock_skill\ndescription: Synthetic skill for script test\n---\n",
            encoding="utf-8",
        )
        (custom_dir / "scripts" / "mock_cli.py").write_text(
            "import sys\nprint('MOCK_CG_CLI:' + ' '.join(sys.argv[1:]))\n",
            encoding="utf-8",
        )
        is_err, text = self._call_tool(
            "invoke_skill_cli",
            {"skill_name": "custom_mock_skill", "args": "mock_cli.py greet"},
        )
        self.assertFalse(is_err, text)
        self.assertIn("MOCK_CG_CLI:greet", json.loads(text)["stdout"])

        # Terminal command execution in workspace
        is_err, text = self._call_tool(
            "run_terminal_command", {"command": f'"{sys.executable}" app.py'}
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
            encoding="utf-8",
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
            self.assertIn("multi_edit_file", tool_names)
            self.assertIn("call_downstream_mcp_tool", tool_names)
            self.assertEqual(r3["id"], 3)
            uris = {r["uri"] for r in r3["result"]["resources"]}
            self.assertIn("workspace://instructions/AGENTS.md", uris)
            self.assertIn("skill://codegraph", uris)
            self.assertIn("skill://rea", uris)
        finally:
            _close_proc(proc)

    def test_http_chunked_head_and_auth_token(self) -> None:
        port = 18767
        secret = "test-secret-123"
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
                "--auth-token",
                secret,
                "--workspace",
                str(self.ws),
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
        )
        try:
            for _ in range(30):
                try:
                    with urllib.request.urlopen(
                        f"http://127.0.0.1:{port}/health", timeout=1
                    ) as resp:
                        if resp.status == 200:
                            break
                except Exception:
                    time.sleep(0.1)

            # 1. Unauthorized POST /mcp must return 401
            unauth_req = urllib.request.Request(
                f"http://127.0.0.1:{port}/mcp",
                data=b'{"jsonrpc":"2.0","id":1,"method":"ping"}',
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(unauth_req, timeout=5)
            self.assertEqual(ctx.exception.code, 401)
            ctx.exception.close()

            # 2. HEAD /mcp/<secret> must return 200
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            conn.request("HEAD", f"/mcp/{secret}")
            r_head = conn.getresponse()
            r_head.read()
            self.assertEqual(r_head.status, 200)

            # 3. Chunked HTTP/1.1 POST /mcp/<secret> + keep-alive follow-up
            body1 = json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": 10,
                    "method": "initialize",
                    "params": {"protocolVersion": "2025-03-26"},
                }
            ).encode("utf-8")
            chunk1 = f"{len(body1):x}\r\n".encode("ascii") + body1 + b"\r\n0\r\n\r\n"
            conn.putrequest("POST", f"/mcp/{secret}")
            conn.putheader("Content-Type", "application/json")
            conn.putheader("Transfer-Encoding", "chunked")
            conn.endheaders()
            conn.send(chunk1)
            r1 = conn.getresponse()
            p1 = json.loads(r1.read().decode("utf-8"))
            self.assertEqual(r1.status, 200)
            self.assertEqual(p1["result"]["serverInfo"]["name"], "gemini-local-workspace")

            # 4. Bearer token header on /mcp also works
            body2 = json.dumps({"jsonrpc": "2.0", "id": 11, "method": "ping"}).encode("utf-8")
            chunk2 = f"{len(body2):x}\r\n".encode("ascii") + body2 + b"\r\n0\r\n\r\n"
            conn.putrequest("POST", "/mcp")
            conn.putheader("Content-Type", "application/json")
            conn.putheader("Authorization", f"Bearer {secret}")
            conn.putheader("Transfer-Encoding", "chunked")
            conn.endheaders()
            conn.send(chunk2)
            r2 = conn.getresponse()
            p2 = json.loads(r2.read().decode("utf-8"))
            self.assertEqual(r2.status, 200)
            self.assertEqual(p2["id"], 11)

            # 5. Local /dashboard and /api/events return 200, while proxied (X-Forwarded-For) returns 403
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/dashboard", timeout=5) as d_resp:
                self.assertEqual(d_resp.status, 200)
                self.assertIn("Activity Monitor", d_resp.read().decode("utf-8"))

            with urllib.request.urlopen(
                f"http://127.0.0.1:{port}/api/events?page=1&page_size=2", timeout=5
            ) as e_resp:
                self.assertEqual(e_resp.status, 200)
                ev_data = json.loads(e_resp.read().decode("utf-8"))
                self.assertIn("events", ev_data)
                self.assertIn("counts", ev_data)
                self.assertIn("pagination", ev_data)
                self.assertEqual(ev_data["pagination"]["page_size"], 2)

            proxied_req = urllib.request.Request(
                f"http://127.0.0.1:{port}/dashboard",
                headers={"X-Forwarded-For": "203.0.113.10"},
            )
            with self.assertRaises(urllib.error.HTTPError) as p_ctx:
                urllib.request.urlopen(proxied_req, timeout=5)
            self.assertEqual(p_ctx.exception.code, 403)
            p_ctx.exception.close()

            conn.close()
        finally:
            _close_proc(proc)

    def test_monitor_sqlite_persistence_and_pagination(self) -> None:
        from mcp_core.monitor import ActivityMonitor

        db_file = Path(self.tmpdir.name) / "audit_test.db"
        mon1 = ActivityMonitor(db_path=db_file)
        try:
            for i in range(5):
                ev_id, t0 = mon1.start_tool("read_file", {"path": f"file_{i}.py"})
                mon1.finish_tool(ev_id, t0, output={"total_lines": 10, "start_line": 1, "end_line": 10})
            ev_id, t0 = mon1.start_tool("edit_file", {"path": "app.py", "old_text": "a", "new_text": "b"})
            mon1.finish_tool(ev_id, t0, output={"replacements": 1, "diff": "-a\n+b\n"})
        finally:
            mon1.close()

        # Re-open SQLite DB to verify persistence across restarts + pagination & filtering
        mon2 = ActivityMonitor(db_path=db_file)
        try:
            p1 = mon2.query_events(page=1, page_size=2)
            self.assertEqual(p1["pagination"]["total_items"], 6)
            self.assertEqual(p1["pagination"]["total_pages"], 3)
            self.assertEqual(len(p1["events"]), 2)
            self.assertEqual(p1["events"][0]["tool"], "edit_file")

            p2 = mon2.query_events(page=2, page_size=2)
            self.assertEqual(len(p2["events"]), 2)
            self.assertEqual(p2["events"][0]["target"], "file_3.py")

            filtered = mon2.query_events(page=1, page_size=10, category="WRITE", query="app.py")
            self.assertEqual(filtered["pagination"]["total_items"], 1)
            self.assertIn("+b", filtered["events"][0]["diff"])
        finally:
            mon2.close()

    def test_workspace_gate_and_rule_discovery(self) -> None:
        # Add nested rule files (.agents/rules and .gemini/rules)
        agents_rules = self.ws / ".agents" / "rules"
        agents_rules.mkdir(parents=True)
        (agents_rules / "coding.md").write_text("Use strict typing.\n", encoding="utf-8")
        gemini_rules = self.ws / ".gemini" / "rules"
        gemini_rules.mkdir(parents=True)
        (gemini_rules / "style.md").write_text("Keep diffs minimal.\n", encoding="utf-8")

        # 1. initialize returns protocol-level instructions
        init_resp = self.server.handle_message(
            {"jsonrpc": "2.0", "id": 99, "method": "initialize", "params": {"protocolVersion": "2025-03-26"}}
        )
        assert init_resp is not None
        self.assertIn("set_workspace", init_resp["result"].get("instructions", ""))

        # 2. Mutating/exec tools MUST fail before set_workspace is called
        is_err, text = self._call_tool(
            "edit_file",
            {"path": "app.py", "old_text": "Hello", "new_text": "Hi", "workspace_path": str(self.ws)},
        )
        self.assertTrue(is_err)
        self.assertIn("MUST call set_workspace", text)

        is_err, text = self._call_tool(
            "run_terminal_command",
            {"command": "echo hi", "workspace_path": str(self.ws)},
        )
        self.assertTrue(is_err)
        self.assertIn("MUST call set_workspace", text)

        # 3. Uninitialized read_file auto-attaches agent_instructions + warning
        is_err, text = self._call_tool(
            "read_file", {"path": "app.py", "workspace_path": str(self.ws)}
        )
        self.assertFalse(is_err, text)
        read_data = json.loads(text)
        self.assertIn("warning", read_data)
        rule_paths = [d["path"] for d in read_data["agent_instructions"]]
        self.assertIn("AGENTS.md", rule_paths)
        self.assertIn(".agents/rules/coding.md", rule_paths)
        self.assertIn(".gemini/rules/style.md", rule_paths)

        # 4. After set_workspace, edit_file succeeds
        is_err, text = self._call_tool("set_workspace", {"path": str(self.ws)})
        self.assertFalse(is_err, text)
        is_err, text = self._call_tool(
            "edit_file", {"path": "app.py", "old_text": "Hello", "new_text": "Hi"}
        )
        self.assertFalse(is_err, text)


if __name__ == "__main__":
    unittest.main()
