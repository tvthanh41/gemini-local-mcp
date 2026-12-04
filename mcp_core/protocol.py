"""Zero-dependency MCP JSON-RPC 2.0 server supporting stdio and Streamable HTTP."""

from __future__ import annotations

import hmac
import json
import queue
import sys
import traceback
import uuid
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable
from urllib.parse import parse_qs, urlsplit

from .dashboard_html import DASHBOARD_HTML
from .monitor import ActivityMonitor, format_sse

SUPPORTED_PROTOCOL_VERSION = "2025-03-26"


@dataclass
class ToolDef:
    name: str
    description: str
    input_schema: dict[str, Any]
    handler: Callable[..., Any]


class MCPServer:
    """Lightweight, standards-compliant MCP server (stdio + Streamable HTTP)."""

    def __init__(
        self,
        name: str,
        version: str = "1.0.0",
        monitor: ActivityMonitor | None = None,
        instructions: str | None = None,
    ) -> None:
        self.name = name
        self.version = version
        self.monitor = monitor or ActivityMonitor()
        self.instructions = instructions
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
                init_payload: dict[str, Any] = {
                    "protocolVersion": client_version,
                    "capabilities": {
                        "tools": {"listChanged": False},
                        "resources": {"subscribe": False, "listChanged": False},
                        "prompts": {"listChanged": False},
                    },
                    "serverInfo": {"name": self.name, "version": self.version},
                }
                if self.instructions:
                    init_payload["instructions"] = self.instructions
                return self._result(req_id, init_payload)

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
                ev_id, start_mono = self.monitor.start_tool(tool_name, arguments)
                try:
                    output = tool.handler(**arguments)
                    self.monitor.finish_tool(ev_id, start_mono, output=output)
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
                    self.monitor.finish_tool(ev_id, start_mono, error=str(exc))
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
        for stream in (sys.stdin, sys.stdout, sys.stderr):
            reconf = getattr(stream, "reconfigure", None)
            if callable(reconf):
                try:
                    reconf(encoding="utf-8", errors="replace")
                except Exception:
                    pass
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

    def run_http(
        self,
        host: str = "127.0.0.1",
        port: int = 8765,
        auth_token: str | None = None,
    ) -> None:
        """Run the MCP server over Streamable HTTP (POST /mcp or /, GET /health)."""
        mcp_server = self
        active_sessions: set[str] = set()
        expected_token = (auth_token or "").strip() or None
        mcp_paths = {"/mcp", "/mcp/", "/"}
        if expected_token:
            mcp_paths.add(f"/mcp/{expected_token}")
            mcp_paths.add(f"/mcp/{expected_token}/")

        class MCPHTTPHandler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"
            timeout = 120

            def handle_one_request(self) -> None:
                """Silently close idle HTTP/1.1 keep-alive connections without logging fake timeouts."""
                try:
                    self.raw_requestline = self.rfile.readline(65537)
                    if len(self.raw_requestline) > 65536:
                        self.requestline = ""
                        self.request_version = ""
                        self.command = ""
                        self.send_error(414)
                        return
                    if not self.raw_requestline:
                        self.close_connection = True
                        return
                    if not self.parse_request():
                        return
                    mname = "do_" + self.command
                    if not hasattr(self, mname):
                        self.send_error(501, f"Unsupported method ({self.command!r})")
                        return
                    method = getattr(self, mname)
                    method()
                    self.wfile.flush()
                except TimeoutError:
                    # Normal idle keep-alive expiration from tunnel/proxy; close quietly.
                    self.close_connection = True
                    return
                except (ConnectionResetError, ConnectionAbortedError, BrokenPipeError):
                    self.close_connection = True
                    return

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

            def _is_authorized(self, clean_path: str) -> bool:
                if not expected_token:
                    return True
                # Allow secret path /mcp/<token> (convenient for Gemini Web URL box)
                if clean_path.rstrip("/") == f"/mcp/{expected_token}":
                    return True
                # Or standard Authorization: Bearer <token>
                auth_header = self.headers.get("Authorization") or ""
                if auth_header.lower().startswith("bearer "):
                    provided = auth_header[7:].strip()
                    if hmac.compare_digest(provided, expected_token):
                        return True
                return False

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
                            while True:
                                trailer = self.rfile.readline()
                                if not trailer or trailer in (b"\r\n", b"\n"):
                                    break
                            break
                        chunks.append(self.rfile.read(chunk_size))
                        self.rfile.readline()
                    return b"".join(chunks)

                length = int(self.headers.get("Content-Length", "0") or "0")
                return self.rfile.read(length) if length > 0 else b""

            def _safe_write(self, data: bytes) -> None:
                try:
                    self.wfile.write(data)
                except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
                    pass

            def _send_json(
                self, status: int, body: Any, headers: dict[str, str] | None = None
            ) -> None:
                data = json.dumps(body, ensure_ascii=False).encode("utf-8")
                try:
                    self.send_response(status)
                    self._send_cors_headers()
                    self.send_header("Content-Type", "application/json; charset=utf-8")
                    self.send_header("Content-Length", str(len(data)))
                    if headers:
                        for k, v in headers.items():
                            self.send_header(k, v)
                    self.end_headers()
                    self._safe_write(data)
                except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
                    pass

            def _send_empty(
                self, status: int, headers: dict[str, str] | None = None
            ) -> None:
                try:
                    self.send_response(status)
                    self._send_cors_headers()
                    self.send_header("Content-Length", "0")
                    if headers:
                        for k, v in headers.items():
                            self.send_header(k, v)
                    self.end_headers()
                except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
                    pass

            def do_OPTIONS(self) -> None:
                self._send_empty(204)

            def do_HEAD(self) -> None:
                clean_path = self.path.split("?", 1)[0]
                if clean_path == "/health":
                    self._send_empty(200, {"Content-Type": "application/json; charset=utf-8"})
                    return
                if clean_path in mcp_paths:
                    if not self._is_authorized(clean_path):
                        self._send_empty(401)
                        return
                    self._send_empty(200, {"Content-Type": "application/json; charset=utf-8"})
                    return
                self._send_empty(404)

            def _is_local_request(self) -> bool:
                """Allow dashboard/monitor endpoints ONLY from direct localhost (block tunnel proxies)."""
                client_ip = (self.client_address[0] if self.client_address else "")
                if client_ip not in ("127.0.0.1", "::1", "::ffff:127.0.0.1"):
                    return False
                for proxy_hdr in ("X-Forwarded-For", "Forwarded", "CF-Connecting-IP", "X-Real-IP"):
                    if self.headers.get(proxy_hdr):
                        return False
                return True

            def _send_html(self, status: int, html: str) -> None:
                data = html.encode("utf-8")
                try:
                    self.send_response(status)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.send_header("Content-Length", str(len(data)))
                    self.send_header("Cache-Control", "no-store")
                    self.end_headers()
                    self._safe_write(data)
                except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
                    pass

            def _stream_sse_events(self) -> None:
                sub_q = mcp_server.monitor.subscribe()
                try:
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                    self.send_header("Cache-Control", "no-cache")
                    self.send_header("Connection", "keep-alive")
                    self.end_headers()
                    self._safe_write(b": connected\n\n")
                    self.wfile.flush()
                    while True:
                        try:
                            item = sub_q.get(timeout=15)
                            self.wfile.write(format_sse(item))
                            self.wfile.flush()
                        except queue.Empty:
                            self.wfile.write(b": keepalive\n\n")
                            self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
                    pass
                finally:
                    mcp_server.monitor.unsubscribe(sub_q)

            def do_GET(self) -> None:
                clean_path = self.path.split("?", 1)[0]
                if clean_path in ("/dashboard", "/dashboard/"):
                    if not self._is_local_request():
                        self._send_json(403, {"error": "Dashboard is only accessible from localhost."})
                        return
                    self._send_html(200, DASHBOARD_HTML)
                    return
                if clean_path == "/api/events":
                    if not self._is_local_request():
                        self._send_json(403, {"error": "Monitor API is only accessible from localhost."})
                        return
                    qs = parse_qs(urlsplit(self.path).query)
                    try:
                        page = int(qs.get("page", ["1"])[0])
                    except ValueError:
                        page = 1
                    try:
                        page_size = int(qs.get("page_size", ["25"])[0])
                    except ValueError:
                        page_size = 25
                    category = qs.get("category", ["ALL"])[0]
                    query = qs.get("q", [""])[0]
                    self._send_json(
                        200,
                        mcp_server.monitor.query_events(
                            page=page,
                            page_size=page_size,
                            category=category,
                            query=query,
                        ),
                    )
                    return
                if clean_path == "/api/events/stream":
                    if not self._is_local_request():
                        self._send_json(403, {"error": "Monitor stream is only accessible from localhost."})
                        return
                    self._stream_sse_events()
                    return
                if clean_path == "/health":
                    self._send_json(
                        200,
                        {
                            "status": "ok",
                            "server": mcp_server.name,
                            "version": mcp_server.version,
                            "transport": "streamable-http",
                            "auth_enabled": bool(expected_token),
                        },
                    )
                    return
                if clean_path in mcp_paths:
                    if not self._is_authorized(clean_path):
                        self._send_json(401, {"error": "Unauthorized"})
                        return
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
                    if not self._is_authorized(clean_path):
                        self._send_json(401, {"error": "Unauthorized"})
                        return
                    sid = self.headers.get("Mcp-Session-Id")
                    if sid:
                        active_sessions.discard(sid)
                    self._send_empty(204)
                    return
                self._send_json(404, {"error": "Not found"})

            def do_POST(self) -> None:
                clean_path = self.path.split("?", 1)[0]
                if clean_path == "/api/events/clear":
                    if not self._is_local_request():
                        self._send_json(403, {"error": "Monitor API is only accessible from localhost."})
                        return
                    mcp_server.monitor.clear()
                    self._send_json(200, {"cleared": True})
                    return
                if clean_path not in mcp_paths:
                    self._send_json(404, {"error": "Use POST /mcp"})
                    return
                if not self._is_authorized(clean_path):
                    self._send_json(401, {"error": "Unauthorized"})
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
                        self._send_empty(202, headers=extra_headers)
                        return
                    self._send_json(200, responses, headers=extra_headers)
                    return

                method = payload.get("method") if isinstance(payload, dict) else None
                log_path = "/mcp/<token>" if expected_token and expected_token in clean_path else clean_path
                sys.stderr.write(f"[{mcp_server.name} HTTP] MCP method={method} path={log_path}\n")
                sys.stderr.flush()

                if method == "initialize" and not sid:
                    sid = uuid.uuid4().hex
                    active_sessions.add(sid)
                    extra_headers["Mcp-Session-Id"] = sid

                resp = mcp_server.handle_message(payload)
                if resp is None:
                    self._send_empty(202, headers=extra_headers)
                    return
                self._send_json(200, resp, headers=extra_headers)

        httpd = ThreadingHTTPServer((host, port), MCPHTTPHandler)
        httpd.daemon_threads = True
        endpoint_hint = (
            f"http://{host}:{port}/mcp/<auth-token> (or /mcp with Authorization: Bearer)"
            if expected_token
            else f"http://{host}:{port}/mcp"
        )
        sys.stderr.write(
            f"[{self.name}] Streamable HTTP MCP server listening on {endpoint_hint}\n"
            f"[{self.name}] Local Activity Dashboard: http://{host}:{port}/dashboard\n"
        )
        sys.stderr.flush()
        try:
            httpd.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            httpd.server_close()
