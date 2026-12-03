#!/usr/bin/env python3
"""Helper script to register gemini-local-workspace MCP in ~/.gemini/settings.json."""

from __future__ import annotations

import argparse
import json
import shutil
import sys
from datetime import datetime
from pathlib import Path


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Add gemini-local-workspace MCP server to ~/.gemini/settings.json"
    )
    parser.add_argument(
        "--mode",
        choices=["stdio", "http"],
        default="stdio",
        help="Connection mode: stdio (recommended) or http (Streamable HTTP).",
    )
    parser.add_argument(
        "--name",
        default="local-workspace",
        help="MCP server key name in settings.json (default: local-workspace).",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=8765,
        help="HTTP port when using --mode http (default: 8765).",
    )
    parser.add_argument(
        "--allowed-roots",
        default="",
        help="Optional comma-separated allowed directories (e.g., ~/Projects,~/Work).",
    )
    parser.add_argument(
        "--settings-path",
        default="~/.gemini/settings.json",
        help="Path to Gemini CLI settings.json (default: ~/.gemini/settings.json).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print the resulting configuration without modifying settings.json.",
    )
    args = parser.parse_args()

    server_py = (Path(__file__).resolve().parent / "server.py").resolve()
    settings_path = Path(args.settings_path).expanduser().resolve()

    if args.mode == "stdio":
        entry: dict = {
            "command": sys.executable or "python3",
            "args": [str(server_py)],
            "timeout": 120000,
        }
        if args.allowed_roots:
            entry["env"] = {"MCP_ALLOWED_ROOTS": args.allowed_roots}
    else:
        entry = {
            "httpUrl": f"http://127.0.0.1:{args.port}/mcp",
            "timeout": 120000,
        }

    existing: dict = {}
    if settings_path.exists():
        existing = json.loads(settings_path.read_text(encoding="utf-8"))

    existing.setdefault("mcpServers", {})
    existing["mcpServers"][args.name] = entry

    formatted = json.dumps(existing, indent=2, ensure_ascii=False) + "\n"
    if args.dry_run:
        print(formatted)
        return

    settings_path.parent.mkdir(parents=True, exist_ok=True)
    if settings_path.exists():
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        backup = settings_path.with_suffix(f".json.bak_{ts}")
        shutil.copy2(settings_path, backup)
        print(f"Backed up existing settings to: {backup}")

    settings_path.write_text(formatted, encoding="utf-8")
    print(f"Updated {settings_path} with MCP server '{args.name}' ({args.mode} mode).")
    print("Restart Gemini CLI and run '/mcp list' to verify the connection.")


if __name__ == "__main__":
    main()
