"""MCP-to-MCP stdio bridge for proxying downstream MCP servers (e.g. codegraph, rea)."""

from __future__ import annotations

import json
import os
import queue
import shutil
import subprocess
import threading
from pathlib import Path
from typing import Any

from .skills import KNOWN_SKILL_HINTS
from .workspace import WorkspaceError, WorkspaceManager

MCP_CONFIG_CANDIDATES = [
    ".mcp.json",
    "mcp.json",
    ".gemini/settings.json",
    ".cursor/mcp.json",
    ".claude/settings.json",
]


class DownstreamMCPError(RuntimeError):
    """Raised when communicating with a downstream stdio MCP server fails."""


def _build_popen_cmd(command: str, args: list[str]) -> list[str]:
    """Resolve executable and wrap .cmd/.bat scripts via cmd.exe on Windows."""
    resolved = shutil.which(command) or command
    if os.name == "nt" and resolved.lower().endswith((".cmd", ".bat")):
        return ["cmd.exe", "/c", resolved, *args]
    return [resolved, *args]


class DownstreamStdioSession:
    """Manages a persistent JSON-RPC 2.0 stdio session with a downstream MCP server (Windows/macOS/Linux)."""

    def __init__(
        self,
        command: str,
        args: list[str],
        cwd: str,
        env: dict[str, str] | None = None,
        timeout: float = 30.0,
    ) -> None:
        self.command = command
        self.args = args
        self.cwd = cwd
        self.timeout = timeout
        self._lock = threading.Lock()
        self._next_id = 1
        self._initialized = False
        self._stdout_queue: queue.Queue[str | None] = queue.Queue()

        merged_env = os.environ.copy()
        merged_env.setdefault("PYTHONIOENCODING", "utf-8")
        if env:
            merged_env.update({str(k): str(v) for k, v in env.items()})

        popen_cmd = _build_popen_cmd(command, args)
        self.proc = subprocess.Popen(
            popen_cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            cwd=cwd,
            env=merged_env,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
        )
        self._reader_thread = threading.Thread(target=self._pump_stdout, daemon=True)
        self._reader_thread.start()

    def _pump_stdout(self) -> None:
        assert self.proc.stdout is not None
        try:
            for line in self.proc.stdout:
                self._stdout_queue.put(line)
        except Exception:
            pass
        finally:
            self._stdout_queue.put(None)

    def is_alive(self) -> bool:
        return self.proc.poll() is None

    def _read_line_with_timeout(self, timeout: float) -> str:
        try:
            line = self._stdout_queue.get(timeout=timeout)
        except queue.Empty as exc:
            raise DownstreamMCPError(
                f"Timed out waiting for response from downstream MCP '{self.command}'."
            ) from exc
        if line is None:
            err = ""
            if self.proc.stderr:
                try:
                    err = self.proc.stderr.read()[:2000]
                except Exception:
                    pass
            raise DownstreamMCPError(
                f"Downstream MCP '{self.command}' closed stdout unexpectedly. stderr: {err}"
            )
        return line

    def send_request(
        self, method: str, params: dict[str, Any] | None = None, timeout: float | None = None
    ) -> Any:
        with self._lock:
            if not self.is_alive():
                raise DownstreamMCPError(f"Downstream MCP '{self.command}' is not running.")
            req_id = self._next_id
            self._next_id += 1
            payload: dict[str, Any] = {
                "jsonrpc": "2.0",
                "id": req_id,
                "method": method,
            }
            if params is not None:
                payload["params"] = params

            assert self.proc.stdin is not None
            self.proc.stdin.write(json.dumps(payload) + "\n")
            self.proc.stdin.flush()

            wait = timeout or self.timeout
            while True:
                raw = self._read_line_with_timeout(wait).strip()
                if not raw:
                    continue
                try:
                    msg = json.loads(raw)
                except json.JSONDecodeError:
                    # Ignore non-JSON noise if a noisy server printed to stdout.
                    continue
                if msg.get("id") == req_id:
                    if "error" in msg and msg["error"] is not None:
                        raise DownstreamMCPError(
                            f"Downstream MCP error on '{method}': {msg['error']}"
                        )
                    return msg.get("result")

    def send_notification(
        self, method: str, params: dict[str, Any] | None = None
    ) -> None:
        with self._lock:
            if not self.is_alive():
                return
            payload: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
            if params is not None:
                payload["params"] = params
            assert self.proc.stdin is not None
            self.proc.stdin.write(json.dumps(payload) + "\n")
            self.proc.stdin.flush()

    def ensure_initialized(self) -> dict[str, Any]:
        if self._initialized:
            return {"already_initialized": True}
        result = self.send_request(
            "initialize",
            {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "gemini-local-mcp-bridge", "version": "1.0.0"},
            },
        )
        self.send_notification("notifications/initialized")
        self._initialized = True
        return result or {}

    def close(self) -> None:
        try:
            if self.proc.stdin and not self.proc.stdin.closed:
                self.proc.stdin.close()
        except Exception:
            pass
        if self.is_alive():
            self.proc.terminate()
            try:
                self.proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                try:
                    self.proc.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    pass
        for pipe in (self.proc.stdout, self.proc.stderr):
            try:
                if pipe and not pipe.closed:
                    pipe.close()
            except Exception:
                pass


class MCPBridgeManager:
    """Discovers project MCP configs and proxies calls to downstream stdio MCP servers."""

    def __init__(self, workspace: WorkspaceManager) -> None:
        self.workspace = workspace
        self._sessions: dict[str, DownstreamStdioSession] = {}
        self._lock = threading.Lock()

    def discover_project_mcps(
        self, workspace_path: str | None = None
    ) -> dict[str, Any]:
        ws = self.workspace.resolve_workspace(workspace_path)
        servers: dict[str, dict[str, Any]] = {}

        for rel in MCP_CONFIG_CANDIDATES:
            cfg_path = ws / rel
            if not cfg_path.exists() or not cfg_path.is_file():
                continue
            try:
                data = json.loads(cfg_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            mcp_servers = data.get("mcpServers")
            if isinstance(mcp_servers, dict):
                for name, cfg in mcp_servers.items():
                    if isinstance(cfg, dict):
                        servers[name] = {
                            "source": rel,
                            "command": cfg.get("command"),
                            "args": cfg.get("args", []),
                            "env": cfg.get("env", {}),
                            "cwd": cfg.get("cwd"),
                            "httpUrl": cfg.get("httpUrl") or cfg.get("url"),
                        }

        # Add automatic preset entries for installed known skill MCPs if not already configured.
        for name in ("codegraph", "rea"):
            if name not in servers:
                hint = KNOWN_SKILL_HINTS[name]
                bin_path = shutil.which(hint["cli_binary"])
                if bin_path:
                    servers[name] = {
                        "source": "auto-detected-in-PATH",
                        "command": hint["mcp_command"][0],
                        "args": hint["mcp_command"][1:],
                        "env": {},
                        "cwd": str(ws),
                    }

        return {
            "workspace": str(ws),
            "configured_servers": servers,
            "active_bridge_sessions": list(self._sessions.keys()),
        }

    def _resolve_server_spec(
        self,
        server_name: str | None,
        command: str | None,
        args: list[str] | None,
        cwd: str | None,
        env: dict[str, str] | None,
        workspace_path: str | None,
    ) -> tuple[str, str, list[str], str, dict[str, str]]:
        ws = self.workspace.resolve_workspace(workspace_path)
        run_cwd = str(ws)
        if cwd:
            _, resolved_cwd = self.workspace.resolve_file_path(cwd, str(ws))
            run_cwd = str(resolved_cwd)

        if server_name and not command:
            discovered = self.discover_project_mcps(str(ws))["configured_servers"]
            if server_name not in discovered:
                raise WorkspaceError(
                    f"Downstream MCP server '{server_name}' not found in project config or PATH. "
                    f"Known servers: {list(discovered.keys())}. You may also pass 'command' and 'args' directly."
                )
            spec = discovered[server_name]
            if not spec.get("command"):
                raise WorkspaceError(
                    f"Server '{server_name}' does not have a stdio 'command' configured."
                )
            command = spec["command"]
            args = list(spec.get("args") or [])
            merged_env = dict(spec.get("env") or {})
            if env:
                merged_env.update(env)
            if spec.get("cwd") and not cwd:
                run_cwd = str((ws / spec["cwd"]).resolve())
            key = f"{server_name}@{run_cwd}"
            return key, command, args, run_cwd, merged_env

        if not command:
            raise WorkspaceError(
                "Provide either 'server_name' (from project MCP config) or 'command'."
            )
        arg_list = [str(a) for a in (args or [])]
        key = f"{command}:{' '.join(arg_list)}@{run_cwd}"
        return key, command, arg_list, run_cwd, dict(env or {})

    def _get_or_create_session(
        self,
        key: str,
        command: str,
        args: list[str],
        cwd: str,
        env: dict[str, str],
    ) -> DownstreamStdioSession:
        with self._lock:
            existing = self._sessions.get(key)
            if existing and existing.is_alive():
                return existing
            if existing:
                existing.close()
            session = DownstreamStdioSession(
                command=command, args=args, cwd=cwd, env=env
            )
            session.ensure_initialized()
            self._sessions[key] = session
            return session

    def list_tools(
        self,
        server_name: str | None = None,
        command: str | None = None,
        args: list[str] | None = None,
        cwd: str | None = None,
        env: dict[str, str] | None = None,
        workspace_path: str | None = None,
    ) -> dict[str, Any]:
        key, cmd, arg_list, run_cwd, merged_env = self._resolve_server_spec(
            server_name, command, args, cwd, env, workspace_path
        )
        session = self._get_or_create_session(key, cmd, arg_list, run_cwd, merged_env)
        try:
            result = session.send_request("tools/list", {})
        except DownstreamMCPError:
            self.close_sessions(key)
            raise
        return {
            "session_key": key,
            "tools": (result or {}).get("tools", []),
        }

    def call_tool(
        self,
        tool_name: str,
        arguments: dict[str, Any] | None = None,
        server_name: str | None = None,
        command: str | None = None,
        args: list[str] | None = None,
        cwd: str | None = None,
        env: dict[str, str] | None = None,
        workspace_path: str | None = None,
    ) -> dict[str, Any]:
        key, cmd, arg_list, run_cwd, merged_env = self._resolve_server_spec(
            server_name, command, args, cwd, env, workspace_path
        )
        session = self._get_or_create_session(key, cmd, arg_list, run_cwd, merged_env)
        try:
            result = session.send_request(
                "tools/call",
                {"name": tool_name, "arguments": arguments or {}},
                timeout=120.0,
            )
        except DownstreamMCPError:
            self.close_sessions(key)
            raise
        return {
            "session_key": key,
            "tool_name": tool_name,
            "result": result,
        }

    def close_sessions(self, session_key: str | None = None) -> dict[str, Any]:
        closed: list[str] = []
        with self._lock:
            if session_key:
                sess = self._sessions.pop(session_key, None)
                if sess:
                    sess.close()
                    closed.append(session_key)
            else:
                for k, sess in list(self._sessions.items()):
                    sess.close()
                    closed.append(k)
                self._sessions.clear()
        return {"closed_sessions": closed}
