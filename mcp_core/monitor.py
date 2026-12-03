"""Real-time activity monitor and audit event store for local dashboard visualization."""

from __future__ import annotations

import json
import queue
import threading
import time
from collections import deque
from datetime import datetime
from typing import Any, Callable

TOOL_CATEGORIES: dict[str, str] = {
    # READ
    "read_file": "READ",
    "list_directory": "READ",
    "search_code": "READ",
    "discover_skills": "READ",
    "read_skill": "READ",
    "get_workspace": "READ",
    "discover_project_mcps": "READ",
    # WRITE
    "edit_file": "WRITE",
    "multi_edit_file": "WRITE",
    "write_file": "WRITE",
    "delete_file": "WRITE",
    # EXEC
    "run_terminal_command": "EXEC",
    "invoke_skill_cli": "EXEC",
    "call_downstream_mcp_tool": "EXEC",
    "list_downstream_mcp_tools": "EXEC",
    # WORKSPACE
    "set_workspace": "WORKSPACE",
    "close_downstream_mcp": "WORKSPACE",
}


def _truncate_str(value: str, limit: int = 4000) -> str:
    if len(value) <= limit:
        return value
    return value[:limit] + f"\n... [truncated {len(value) - limit} chars]"


def _sanitize_args(arguments: dict[str, Any]) -> dict[str, Any]:
    """Keep argument details readable without storing massive file contents."""
    cleaned: dict[str, Any] = {}
    for k, v in (arguments or {}).items():
        if isinstance(v, str) and len(v) > 800:
            cleaned[k] = v[:800] + f"... [{len(v)} chars]"
        elif isinstance(v, list) and len(v) > 20:
            cleaned[k] = v[:20] + [f"... [{len(v) - 20} more items]"]
        else:
            cleaned[k] = v
    return cleaned


def _extract_target(tool_name: str, arguments: dict[str, Any]) -> str:
    """Extract the primary file path, command, or downstream tool for quick scanning."""
    args = arguments or {}
    if tool_name == "run_terminal_command":
        cmd = str(args.get("command", "")).strip()
        shell = args.get("shell")
        prefix = f"[{shell}] " if shell and shell != "auto" else ""
        return (prefix + cmd)[:240]
    if tool_name == "invoke_skill_cli":
        skill = args.get("skill_name", "")
        cli_args = args.get("args", "")
        return f"{skill} {cli_args}".strip()[:240]
    if tool_name in ("call_downstream_mcp_tool", "list_downstream_mcp_tools"):
        srv = args.get("server_name") or args.get("command") or "downstream"
        tname = args.get("tool_name", "")
        return f"{srv} -> {tname}".strip(" ->")[:240]
    if tool_name == "search_code":
        q = args.get("query", "")
        p = args.get("path", ".")
        return f'"{q}" in {p}'[:240]
    if tool_name == "read_skill":
        return str(args.get("skill_name", ""))[:240]
    if tool_name in ("read_file", "edit_file", "multi_edit_file", "write_file", "delete_file", "list_directory", "set_workspace"):
        p = str(args.get("path", "."))
        if tool_name == "read_file":
            s = args.get("start_line")
            e = args.get("end_line")
            if s or e:
                return f"{p} (L{s or 1}-L{e or 250})"[:240]
        if tool_name == "multi_edit_file":
            edits = args.get("edits")
            if isinstance(edits, list):
                return f"{p} ({len(edits)} edits)"[:240]
        return p[:240]
    return tool_name


class ActivityMonitor:
    """Thread-safe ring buffer + SSE pub/sub broadcaster for MCP tool invocations."""

    def __init__(
        self,
        max_events: int = 500,
        status_provider: Callable[[], dict[str, Any]] | None = None,
    ) -> None:
        self._max_events = max_events
        self._events: deque[dict[str, Any]] = deque(maxlen=max_events)
        self._lock = threading.Lock()
        self._next_id = 1
        self._subscribers: set[queue.Queue[dict[str, Any]]] = set()
        self._status_provider = status_provider

    def set_status_provider(self, provider: Callable[[], dict[str, Any]]) -> None:
        self._status_provider = provider

    def _get_status(self) -> dict[str, Any]:
        if self._status_provider:
            try:
                return self._status_provider()
            except Exception:
                return {}
        return {}

    def _broadcast(self, event: dict[str, Any]) -> None:
        dead: list[queue.Queue[dict[str, Any]]] = []
        with self._lock:
            subs = list(self._subscribers)
        for q in subs:
            try:
                q.put_nowait(event)
            except queue.Full:
                dead.append(q)
        if dead:
            with self._lock:
                for q in dead:
                    self._subscribers.discard(q)

    def start_tool(
        self,
        tool_name: str,
        arguments: dict[str, Any],
        source: str = "http",
    ) -> tuple[int, float]:
        now_mono = time.monotonic()
        status_info = self._get_status()
        ws = (
            (arguments or {}).get("workspace_path")
            or status_info.get("active_workspace")
            or "(unset)"
        )
        with self._lock:
            event_id = self._next_id
            self._next_id += 1
            event: dict[str, Any] = {
                "id": event_id,
                "timestamp": datetime.now().strftime("%H:%M:%S"),
                "iso_time": datetime.now().isoformat(timespec="seconds"),
                "category": TOOL_CATEGORIES.get(tool_name, "OTHER"),
                "tool": tool_name,
                "target": _extract_target(tool_name, arguments),
                "workspace": str(ws),
                "source": source,
                "status": "running",
                "duration_ms": None,
                "arguments": _sanitize_args(arguments),
                "diff": "",
                "output_preview": "",
                "error": "",
            }
            self._events.append(event)
        self._broadcast({"type": "event", "event": event, "meta": status_info})
        return event_id, now_mono

    def finish_tool(
        self,
        event_id: int,
        start_mono: float,
        output: Any = None,
        error: str | None = None,
    ) -> None:
        duration_ms = round((time.monotonic() - start_mono) * 1000, 1)
        diff_text = ""
        preview = ""
        resolved_ws: str | None = None

        if isinstance(output, dict):
            if output.get("workspace"):
                resolved_ws = str(output["workspace"])
            elif output.get("active_workspace"):
                resolved_ws = str(output["active_workspace"])
            if isinstance(output.get("diff"), str) and output["diff"]:
                diff_text = _truncate_str(output["diff"], 8000)
            if "exit_code" in output:
                parts = [f"exit_code={output.get('exit_code')}"]
                if output.get("stdout"):
                    parts.append("STDOUT:\n" + _truncate_str(str(output["stdout"]), 3000))
                if output.get("stderr"):
                    parts.append("STDERR:\n" + _truncate_str(str(output["stderr"]), 2000))
                preview = "\n".join(parts)
            elif "count" in output:
                preview = f"count={output['count']}"
            elif "total_lines" in output:
                preview = (
                    f"lines {output.get('start_line')}-{output.get('end_line')} "
                    f"of {output.get('total_lines')}"
                )
            elif "action" in output:
                preview = f"action={output['action']} ({output.get('bytes_written', 0)} bytes)"
            elif "replacements" in output:
                preview = f"replacements={output['replacements']} ({output.get('line_ending', '')})"
            elif "edits_applied" in output:
                preview = f"edits_applied={output['edits_applied']} ({output.get('line_ending', '')})"
            elif "deleted" in output:
                preview = f"deleted={output['deleted']}"
        elif isinstance(output, str):
            preview = _truncate_str(output, 1000)

        updated_event: dict[str, Any] | None = None
        with self._lock:
            for ev in reversed(self._events):
                if ev["id"] == event_id:
                    ev["status"] = "error" if error else "ok"
                    ev["duration_ms"] = duration_ms
                    if resolved_ws:
                        ev["workspace"] = resolved_ws
                    ev["diff"] = diff_text
                    ev["output_preview"] = preview
                    ev["error"] = _truncate_str(error, 2000) if error else ""
                    updated_event = dict(ev)
                    break

        if updated_event is not None:
            self._broadcast(
                {"type": "event", "event": updated_event, "meta": self._get_status()}
            )

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            events = list(self._events)
        counts = {"total": len(events), "READ": 0, "WRITE": 0, "EXEC": 0, "WORKSPACE": 0, "ERROR": 0}
        for ev in events:
            cat = ev.get("category", "OTHER")
            if cat in counts:
                counts[cat] += 1
            if ev.get("status") == "error":
                counts["ERROR"] += 1
        return {
            "meta": self._get_status(),
            "counts": counts,
            "events": list(reversed(events)),
        }

    def clear(self) -> None:
        with self._lock:
            self._events.clear()
        self._broadcast({"type": "clear", "meta": self._get_status()})

    def subscribe(self) -> queue.Queue[dict[str, Any]]:
        q: queue.Queue[dict[str, Any]] = queue.Queue(maxsize=200)
        with self._lock:
            self._subscribers.add(q)
        return q

    def unsubscribe(self, q: queue.Queue[dict[str, Any]]) -> None:
        with self._lock:
            self._subscribers.discard(q)


def format_sse(payload: dict[str, Any]) -> bytes:
    return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n".encode("utf-8")
