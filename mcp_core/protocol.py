"""Zero-dependency MCP JSON-RPC 2.0 server supporting stdio and Streamable HTTP."""

from __future__ import annotations

import json
import sys
import traceback
import uuid
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable

SUPPORTED_PROTOCOL_VERSION = "2025-03-26"


@dataclass
class ToolDef:
    name: str
    description: str
    input_schema: dict[str, Any]
    handler: Callable[..., Any]


class MCPServer:
    """Lightweight, standards-compliant MCP server (stdio + Streamable HTTP)."""

    def __init__(self, name: str, version: str = "1.0.0") -> None:
        self.name = name
        self.version = version
        self._tools: dict[str, ToolDef] = {}
        self._resource_lister: Callable[[], list[dict[str, Any]]] | None = None
        self._resource_reader: Callable[[str], str] | None = None

    def register_tool(
        self,
        name: str,
        description: str,
        input_schema: dict[str, Any],
        handler: Callable[..., Any],
    ) -> None:
        self._tools[name] = ToolDef(
            name=name,
            description=description,
            input_schema=input_schema,
            handler=handler,
        )

    def set_resource_handlers(
        self,
        lister: Callable[[], list[dict[str, Any]]],
        reader: Callable[[str], str],
    ) -> None:
        self._resource_lister = lister
        self._resource_reader = reader

    def handle_message(self, msg: dict[str, Any]) -> dict[str, Any] | None:
        """Process a single JSON-RPC 2.0 message and return a response dict (or None for notifications)."""
        if not isinstance(msg, dict):
            return self._error(None, -32600, "Invalid Request: expected JSON object.")

        req_id = msg.get("id")
        method = msg.get("method")
        params = msg.get("params") or {}

        # Notifications have no 'id' and must not receive a response.
        if req_id is None:
            return None

        if not isinstance(method, str):
            return self._error(req_id, -32600, "Invalid Request: missing 'method'.")

        try:
            if method == "initialize":
                client_version = params.get("protocolVersion") or SUPPORTED_PROTOCOL_VERSION
                return self._result(
                    req_id,
                    {
                        "protocolVersion": client_version,
                        "capabilities": {
                            "tools": {"listChanged": False},
                            "resources": {"subscribe": False, "listChanged": False},
                            "prompts": {"listChanged": False},
                        },
                        "serverInfo": {"name": self.name, "version": self.version},
                    },
                )

            if method == "ping":
                return self._result(req_id, {})

            if method == "tools/list":
                tools_payload = [
                    {
                        "name": t.name,
                        "description": t.description,
                        "inputSchema": t.input_schema,
                    }
                    for t in self._tools.values()
                ]
                return self._result(req_id, {"tools": tools_payload})

            if method == "tools/call":
                tool_name = params.get("name")
                arguments = params.get("arguments") or {}
                if tool_name not in self._tools:
                    return self._error(req_id, -32602, f"Unknown tool: '{tool_name}'")
                tool = self._tools[tool_name]
                try:
                    output = tool.handler(**arguments)
                    text = (
                        output
                        if isinstance(output, str)
                        else json.dumps(output, ensure_ascii=False, indent=2)
                    )
                    return self._result(
                        req_id,
                        {
                            "content": [{"type": "text", "text": text}],
                            "isError": False,
                        },
                    )
                except Exception as exc:
                    return self._result(
                        req_id,
                        {
                            "content": [{"type": "text", "text": f"Error: {exc}"}],
                            "isError": True,
                        },
                    )

            if method == "resources/list":
                resources = self._resource_lister() if self._resource_lister else []
                return self._result(req_id, {"resources": resources})

            if method == "resources/read":
                uri = params.get("uri", "")
                if not self._resource_reader:
                    return self._error(req_id, -32602, f"Resource not found: '{uri}'")
                text = self._resource_reader(uri)
                return self._result(
                    req_id,
                    {
                        "contents": [
                            {"uri": uri, "mimeType": "text/markdown", "text": text}
                        ]
                    },
                )

            if method == "prompts/list":
                return self._result(req_id, {"prompts": []})

            return self._error(req_id, -32601, f"Method not found: '{method}'")

        except Exception as exc:
            sys.stderr.write(f"[{self.name}] Internal error: {traceback.format_exc()}\n")
            sys.stderr.flush()
            return self._error(req_id, -32603, f"Internal error: {exc}")

    @staticmethod
    def _result(req_id: Any, result: Any) -> dict[str, Any]:
        return {"jsonrpc": "2.0", "id": req_id, "result": result}

    @staticmethod
    def _error(req_id: Any, code: int, message: str) -> dict[str, Any]:
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "error": {"code": code, "message": message},
        }

    def run_stdio(self) -> None:
        """Run the MCP server over newline-delimited JSON-RPC on stdin/stdout."""
        sys.stderr.write(f"[{self.name}] Starting stdio MCP server v{self.version}\n")
        sys.stderr.flush()
        for raw_line in sys.stdin:
            line = raw_line.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except json.JSONDecodeError as exc:
                resp = self._error(None, -32700, f"Parse error: {exc}")
                sys.stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
                sys.stdout.flush()
                continue

            resp = self.handle_message(msg)
            if resp is not None:
                sys.stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
                sys.stdout.flush()

    def run_http(self, host: str = "127.0.0.1", port: int = 8765) -> None:
        """Run the MCP server over Streamable HTTP (POST /mcp or /, GET /health)."""
        mcp_server = self
        active_sessions: set[str] = set()
        mcp_paths = {"/mcp", "/mcp/", "/"}

        class MCPHTTPHandler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, fmt: str, *args: Any) -> None:
                sys.stderr.write(f"[{mcp_server.name} HTTP] {fmt % args}\n")
                sys.stderr.flush()

            def _send_cors_headers(self) -> None:
                self.send_header("Access-Control-Allow-Origin", "*")
                self.send_header(
                    "Access-Control-Allow-Methods", "GET, POST, DELETE, HEAD, OPTIONS"
                )
                self.send_header(
                    "Access-Control-Allow-Headers",
                    "Content-Type, Accept, Authorization, Mcp-Session-Id, MCP-Protocol-Version",
                )
                self.send_header("Access-Control-Expose-Headers", "Mcp-Session-Id")

            def _read_request_body(self) -> bytes:
                """Read HTTP request body supporting both Content-Length and Transfer-Encoding: chunked."""
                te = (self.headers.get("Transfer-Encoding") or "").lower()
                if "chunked" in te:
                    chunks: list[bytes] = []
                    while True:
                        size_line = self.rfile.readline()
                        if not size_line:
                            break
                        size_str = size_line.split(b";", 1)[0].strip()
                        if not size_str:
                            continue
                        chunk_size = int(size_str, 16)
                        if chunk_size == 0:
                            # Consume trailing headers / CRLF after the 0-length terminator.
                            while True:
                                trailer = self.rfile.readline()
                                if not trailer or trailer in (b"\r\n", b"\n"):
                                    break
                            break
                        chunks.append(self.rfile.read(chunk_size))
                        # Consume CRLF following chunk data.
                        self.rfile.readline()
                    return b"".join(chunks)

                length = int(self.headers.get("Content-Length", "0") or "0")
                return self.rfile.read(length) if length > 0 else b""

            def _send_json(
                self, status: int, body: Any, headers: dict[str, str] | None = None
            ) -> None:
                data = json.dumps(body, ensure_ascii=False).encode("utf-8")
                self.send_response(status)
                self._send_cors_headers()
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(data)))
                if headers:
                    for k, v in headers.items():
                        self.send_header(k, v)
                self.end_headers()
                self.wfile.write(data)

            def do_OPTIONS(self) -> None:
                self.send_response(204)
                self._send_cors_headers()
                self.send_header("Content-Length", "0")
                self.end_headers()

            def do_HEAD(self) -> None:
                clean_path = self.path.split("?", 1)[0]
                if clean_path == "/health" or clean_path in mcp_paths:
                    self.send_response(200)
                    self._send_cors_headers()
                    self.send_header("Content-Type", "application/json; charset=utf-8")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                self.send_response(404)
                self._send_cors_headers()
                self.send_header("Content-Length", "0")
                self.end_headers()

            def do_GET(self) -> None:
                clean_path = self.path.split("?", 1)[0]
                if clean_path == "/health":
                    self._send_json(
                        200,
                        {
                            "status": "ok",
                            "server": mcp_server.name,
                            "version": mcp_server.version,
                            "transport": "streamable-http",
                        },
                    )
                    return
                # Per MCP Streamable HTTP spec: return 405 if server does not offer a GET SSE stream.
                if clean_path in mcp_paths:
                    self._send_json(
                        405,
                        {"error": "Method Not Allowed. Use POST for MCP JSON-RPC requests."},
                        headers={"Allow": "POST, DELETE, HEAD, OPTIONS"},
                    )
                    return
                self._send_json(404, {"error": "Not found. Use POST /mcp or GET /health."})

            def do_DELETE(self) -> None:
                clean_path = self.path.split("?", 1)[0]
                if clean_path in mcp_paths:
                    sid = self.headers.get("Mcp-Session-Id")
                    if sid:
                        active_sessions.discard(sid)
                    self.send_response(204)
                    self._send_cors_headers()
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                self._send_json(404, {"error": "Not found"})

            def do_POST(self) -> None:
                clean_path = self.path.split("?", 1)[0]
                if clean_path not in mcp_paths:
                    self._send_json(404, {"error": "Use POST /mcp"})
                    return
                try:
                    raw = self._read_request_body().decode("utf-8")
                    payload = json.loads(raw)
                except Exception as exc:
                    self._send_json(
                        400, mcp_server._error(None, -32700, f"Invalid JSON: {exc}")
                    )
                    return

                extra_headers: dict[str, str] = {}
                sid = self.headers.get("Mcp-Session-Id")

                # Support both single JSON-RPC object and JSON-RPC batch arrays.
                if isinstance(payload, list):
                    responses = []
                    for item in payload:
                        if isinstance(item, dict) and item.get("method") == "initialize" and not sid:
                            sid = uuid.uuid4().hex
                            active_sessions.add(sid)
                            extra_headers["Mcp-Session-Id"] = sid
                        r = mcp_server.handle_message(item)
                        if r is not None:
                            responses.append(r)
                    if not responses:
                        self.send_response(202)
                        self._send_cors_headers()
                        self.send_header("Content-Length", "0")
                        for k, v in extra_headers.items():
                            self.send_header(k, v)
                        self.end_headers()
                        return
                    self._send_json(200, responses, headers=extra_headers)
                    return

                method = payload.get("method") if isinstance(payload, dict) else None
                sys.stderr.write(f"[{mcp_server.name} HTTP] MCP method={method} path={clean_path}\n")
                sys.stderr.flush()

                if method == "initialize" and not sid:
                    sid = uuid.uuid4().hex
                    active_sessions.add(sid)
                    extra_headers["Mcp-Session-Id"] = sid

                resp = mcp_server.handle_message(payload)
                if resp is None:
                    self.send_response(202)
                    self._send_cors_headers()
                    self.send_header("Content-Length", "0")
                    for k, v in extra_headers.items():
                        self.send_header(k, v)
                    self.end_headers()
                    return
                self._send_json(200, resp, headers=extra_headers)

        httpd = ThreadingHTTPServer((host, port), MCPHTTPHandler)
        sys.stderr.write(
            f"[{self.name}] Streamable HTTP MCP server listening on http://{host}:{port}/mcp\n"
        )
        sys.stderr.flush()
        try:
            httpd.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            httpd.server_close()
