"""Real-time activity monitor with SQLite persistence, pagination, and SSE streaming."""

from __future__ import annotations

import json
import math
import queue
import sqlite3
import threading
import time
from datetime import datetime
from pathlib import Path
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
    if tool_name in (
        "read_file",
        "edit_file",
        "multi_edit_file",
        "write_file",
        "delete_file",
        "list_directory",
        "set_workspace",
    ):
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


def _row_to_event(row: sqlite3.Row) -> dict[str, Any]:
    try:
        args_obj = json.loads(row["arguments_json"] or "{}")
    except json.JSONDecodeError:
        args_obj = {}
    return {
        "id": row["id"],
        "timestamp": row["timestamp"],
        "iso_time": row["iso_time"],
        "category": row["category"],
        "tool": row["tool"],
        "target": row["target"],
        "workspace": row["workspace"],
        "source": row["source"],
        "status": row["status"],
        "duration_ms": row["duration_ms"],
        "arguments": args_obj,
        "diff": row["diff"] or "",
        "output_preview": row["output_preview"] or "",
        "error": row["error"] or "",
    }


class ActivityMonitor:
    """Thread-safe SQLite-backed activity store + SSE broadcaster for MCP tool invocations."""

    def __init__(
        self,
        db_path: str | Path | None = None,
        status_provider: Callable[[], dict[str, Any]] | None = None,
    ) -> None:
        self._lock = threading.Lock()
        self._subscribers: set[queue.Queue[dict[str, Any]]] = set()
        self._status_provider = status_provider

        if db_path is None:
            self.db_path = ":memory:"
        else:
            path_str = str(db_path).strip()
            if path_str == ":memory:":
                self.db_path = ":memory:"
            else:
                resolved = Path(path_str).expanduser().resolve()
                resolved.parent.mkdir(parents=True, exist_ok=True)
                self.db_path = str(resolved)

        self._conn = sqlite3.connect(self.db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._init_db()

    def _init_db(self) -> None:
        with self._lock:
            if self.db_path != ":memory:":
                self._conn.execute("PRAGMA journal_mode=WAL")
                self._conn.execute("PRAGMA synchronous=NORMAL")
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp TEXT NOT NULL,
                    iso_time TEXT NOT NULL,
                    category TEXT NOT NULL,
                    tool TEXT NOT NULL,
                    target TEXT NOT NULL,
                    workspace TEXT NOT NULL,
                    source TEXT NOT NULL,
                    status TEXT NOT NULL,
                    duration_ms REAL,
                    arguments_json TEXT NOT NULL,
                    diff TEXT NOT NULL DEFAULT '',
                    output_preview TEXT NOT NULL DEFAULT '',
                    error TEXT NOT NULL DEFAULT ''
                )
                """
            )
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_events_category ON events(category)"
            )
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_events_status ON events(status)"
            )
            self._conn.commit()

    def close(self) -> None:
        with self._lock:
            try:
                self._conn.close()
            except Exception:
                pass

    def set_status_provider(self, provider: Callable[[], dict[str, Any]]) -> None:
        self._status_provider = provider

    def _get_status(self) -> dict[str, Any]:
        meta: dict[str, Any] = {"db_path": self.db_path}
        if self._status_provider:
            try:
                meta.update(self._status_provider() or {})
            except Exception:
                pass
        return meta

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

    def _get_counts_unlocked(self) -> dict[str, int]:
        counts = {
            "total": 0,
            "READ": 0,
            "WRITE": 0,
            "EXEC": 0,
            "WORKSPACE": 0,
            "ERROR": 0,
        }
        for row in self._conn.execute(
            "SELECT category, COUNT(*) AS cnt FROM events GROUP BY category"
        ):
            cat = row["category"]
            cnt = int(row["cnt"])
            counts["total"] += cnt
            if cat in counts:
                counts[cat] = cnt
        err_row = self._conn.execute(
            "SELECT COUNT(*) AS cnt FROM events WHERE status = 'error'"
        ).fetchone()
        if err_row:
            counts["ERROR"] = int(err_row["cnt"])
        return counts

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
        ts = datetime.now().strftime("%H:%M:%S")
        iso = datetime.now().isoformat(timespec="seconds")
        category = TOOL_CATEGORIES.get(tool_name, "OTHER")
        target = _extract_target(tool_name, arguments)
        sanitized_args = _sanitize_args(arguments)
        args_json = json.dumps(sanitized_args, ensure_ascii=False)

        with self._lock:
            cur = self._conn.execute(
                """
                INSERT INTO events (
                    timestamp, iso_time, category, tool, target, workspace,
                    source, status, duration_ms, arguments_json, diff, output_preview, error
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '', '', '')
                """,
                (ts, iso, category, tool_name, target, str(ws), source, "running", None, args_json),
            )
            self._conn.commit()
            event_id = int(cur.lastrowid)
            counts = self._get_counts_unlocked()

        event: dict[str, Any] = {
            "id": event_id,
            "timestamp": ts,
            "iso_time": iso,
            "category": category,
            "tool": tool_name,
            "target": target,
            "workspace": str(ws),
            "source": source,
            "status": "running",
            "duration_ms": None,
            "arguments": sanitized_args,
            "diff": "",
            "output_preview": "",
            "error": "",
        }
        self._broadcast(
            {"type": "event", "event": event, "counts": counts, "meta": status_info}
        )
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

        new_status = "error" if error else "ok"
        err_text = _truncate_str(error, 2000) if error else ""

        updated_event: dict[str, Any] | None = None
        counts: dict[str, int] = {}
        with self._lock:
            if resolved_ws:
                self._conn.execute(
                    """
                    UPDATE events
                    SET status = ?, duration_ms = ?, workspace = ?, diff = ?, output_preview = ?, error = ?
                    WHERE id = ?
                    """,
                    (new_status, duration_ms, resolved_ws, diff_text, preview, err_text, event_id),
                )
            else:
                self._conn.execute(
                    """
                    UPDATE events
                    SET status = ?, duration_ms = ?, diff = ?, output_preview = ?, error = ?
                    WHERE id = ?
                    """,
                    (new_status, duration_ms, diff_text, preview, err_text, event_id),
                )
            self._conn.commit()
            row = self._conn.execute(
                "SELECT * FROM events WHERE id = ?", (event_id,)
            ).fetchone()
            if row is not None:
                updated_event = _row_to_event(row)
            counts = self._get_counts_unlocked()

        if updated_event is not None:
            self._broadcast(
                {
                    "type": "event",
                    "event": updated_event,
                    "counts": counts,
                    "meta": self._get_status(),
                }
            )

    def query_events(
        self,
        page: int = 1,
        page_size: int = 25,
        category: str = "ALL",
        query: str = "",
    ) -> dict[str, Any]:
        page = max(1, int(page))
        page_size = max(1, min(int(page_size), 200))
        cat = (category or "ALL").strip().upper()
        q = (query or "").strip()

        where_clauses: list[str] = []
        params: list[Any] = []

        if cat == "ERROR":
            where_clauses.append("status = 'error'")
        elif cat != "ALL":
            where_clauses.append("category = ?")
            params.append(cat)

        if q:
            like = f"%{q}%"
            where_clauses.append(
                "(tool LIKE ? OR target LIKE ? OR workspace LIKE ? OR error LIKE ?)"
            )
            params.extend([like, like, like, like])

        where_sql = f"WHERE {' AND '.join(where_clauses)}" if where_clauses else ""

        with self._lock:
            counts = self._get_counts_unlocked()
            total_row = self._conn.execute(
                f"SELECT COUNT(*) AS cnt FROM events {where_sql}", params
            ).fetchone()
            total_items = int(total_row["cnt"]) if total_row else 0
            total_pages = max(1, math.ceil(total_items / page_size))
            if page > total_pages:
                page = total_pages
            offset = (page - 1) * page_size

            rows = self._conn.execute(
                f"SELECT * FROM events {where_sql} ORDER BY id DESC LIMIT ? OFFSET ?",
                [*params, page_size, offset],
            ).fetchall()

        events = [_row_to_event(r) for r in rows]
        return {
            "meta": self._get_status(),
            "counts": counts,
            "pagination": {
                "page": page,
                "page_size": page_size,
                "total_items": total_items,
                "total_pages": total_pages,
            },
            "events": events,
        }

    def snapshot(self) -> dict[str, Any]:
        return self.query_events(page=1, page_size=50)

    def clear(self) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM events")
            self._conn.commit()
            counts = self._get_counts_unlocked()
        self._broadcast({"type": "clear", "counts": counts, "meta": self._get_status()})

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
