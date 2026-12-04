#!/usr/bin/env python3
"""Gemini Local Workspace & Skill Bridge MCP Server.

Run in stdio mode (default, recommended for Gemini CLI):
    python3 server.py

Run in Streamable HTTP mode:
    python3 server.py --transport http --host 127.0.0.1 --port 8765 --auth-token my-secret
"""

from __future__ import annotations

import argparse
import atexit
import os
from pathlib import Path
from typing import Any

from mcp_core import __version__
from mcp_core.mcp_bridge import MCPBridgeManager
from mcp_core.monitor import ActivityMonitor
from mcp_core.protocol import MCPServer
from mcp_core.skills import SkillManager
from mcp_core.workspace import WorkspaceManager

DEFAULT_DB_PATH = str(Path(__file__).resolve().parent / "data" / "activity_monitor.db")


SERVER_INSTRUCTIONS = (
    "MANDATORY WORKFLOW: Before starting any task in a local project directory, you MUST call "
    "set_workspace(path=...) first. Read ALL project instructions returned in 'agent_instructions' "
    "(including AGENTS.md, GEMINI.md, CLAUDE.md, .agents/rules/*, .gemini/rules/*, .cursor/rules/*) "
    "and follow every rule strictly (such as presenting a plan and waiting for explicit user approval "
    "before editing files or running mutating commands). All write/edit/terminal tools are blocked "
    "until set_workspace has been called for that workspace."
)


def build_server(
    initial_workspace: str | None = None,
    allowed_roots: list[str] | None = None,
    db_path: str | None = None,
) -> tuple[MCPServer, WorkspaceManager, SkillManager, MCPBridgeManager]:
    workspace = WorkspaceManager(
        initial_workspace=initial_workspace,
        allowed_roots=allowed_roots,
    )
    skills = SkillManager(workspace)
    bridge = MCPBridgeManager(workspace)
    monitor = ActivityMonitor(db_path=db_path)
    atexit.register(bridge.close_sessions)
    atexit.register(monitor.close)

    server = MCPServer(
        name="gemini-local-workspace",
        version=__version__,
        monitor=monitor,
        instructions=SERVER_INSTRUCTIONS,
    )
    server.monitor.set_status_provider(
        lambda: {
            "active_workspace": str(workspace.active_workspace)
            if workspace.active_workspace
            else None,
            "allowed_roots": [str(r) for r in workspace.allowed_roots],
        }
    )

    # --- Workspace Management ---
    def handle_set_workspace(path: str) -> dict[str, Any]:
        ws = workspace.set_workspace(path)
        discovered_skills = skills.discover_skills(workspace_path=str(ws))
        discovered_mcps = bridge.discover_project_mcps(workspace_path=str(ws))
        agent_instructions = workspace.load_agent_instructions(workspace_path=str(ws))
        return {
            "active_workspace": str(ws),
            "agent_instructions": agent_instructions,
            "skills_found": [s["name"] for s in discovered_skills["skills"]],
            "detected_known_clis": discovered_skills["detected_known_clis"],
            "project_mcp_servers": list(discovered_mcps["configured_servers"].keys()),
        }

    def handle_get_workspace() -> dict[str, Any]:
        if workspace.active_workspace is None:
            return {
                "active_workspace": None,
                "allowed_roots": [str(r) for r in workspace.allowed_roots],
                "hint": "Call set_workspace(path) with the directory requested by the user.",
            }
        ws = str(workspace.active_workspace)
        return {
            "active_workspace": ws,
            "allowed_roots": [str(r) for r in workspace.allowed_roots],
            "agent_instructions": workspace.load_agent_instructions(workspace_path=ws),
            "skills_found": [
                s["name"] for s in skills.discover_skills(workspace_path=ws)["skills"]
            ],
            "project_mcp_servers": list(
                bridge.discover_project_mcps(workspace_path=ws)[
                    "configured_servers"
                ].keys()
            ),
        }

    server.register_tool(
        name="set_workspace",
        description=(
            "Set the active local code directory requested by the user in the prompt. "
            "Automatically reads AGENTS.md/GEMINI.md/CLAUDE.md instructions from the project root "
            "and discovers installed skills (e.g., rea, codegraph) and project MCP configs."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "path": {
                    "type": "string",
                    "description": "Absolute or ~-expanded path to the target code directory.",
                }
            },
            "required": ["path"],
        },
        handler=handle_set_workspace,
    )

    server.register_tool(
        name="get_workspace",
        description="Get the currently active workspace directory, allowed roots, agent instructions, discovered skills, and project MCP servers.",
        input_schema={"type": "object", "properties": {}},
        handler=handle_get_workspace,
    )

    # --- Code Reading, Searching, and Editing ---
    server.register_tool(
        name="list_directory",
        description="List files and subdirectories inside the active workspace (or a specified workspace_path).",
        input_schema={
            "type": "object",
            "properties": {
                "path": {
                    "type": "string",
                    "description": "Relative path inside the workspace (default: '.').",
                    "default": ".",
                },
                "max_depth": {
                    "type": "integer",
                    "description": "Directory traversal depth from 1 to 6 (default: 2).",
                    "default": 2,
                },
                "include_hidden": {
                    "type": "boolean",
                    "description": "Include dotfiles/hidden directories such as .agents or .gemini.",
                    "default": False,
                },
                "workspace_path": {
                    "type": "string",
                    "description": "Optional override directory if set_workspace was not called.",
                },
            },
        },
        handler=workspace.list_directory,
    )

    server.register_tool(
        name="read_file",
        description="Read a text/source code file with line numbers inside the workspace.",
        input_schema={
            "type": "object",
            "properties": {
                "path": {
                    "type": "string",
                    "description": "File path relative to workspace (or absolute path inside workspace).",
                },
                "start_line": {
                    "type": "integer",
                    "description": "1-based starting line number (default: 1).",
                    "default": 1,
                },
                "end_line": {
                    "type": "integer",
                    "description": "1-based ending line number inclusive (default: 250, max span 1000).",
                    "default": 250,
                },
                "workspace_path": {
                    "type": "string",
                    "description": "Optional workspace directory override.",
                },
            },
            "required": ["path"],
        },
        handler=workspace.read_file,
    )

    server.register_tool(
        name="search_code",
        description="Search for text or regex patterns across source files in the workspace (uses ripgrep when available).",
        input_schema={
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Search text or regex pattern."},
                "path": {
                    "type": "string",
                    "description": "Subdirectory or file to search within (default: '.').",
                    "default": ".",
                },
                "file_glob": {
                    "type": "string",
                    "description": "Optional filename glob filter (e.g. '*.py', '*.ts').",
                    "default": "",
                },
                "is_regex": {
                    "type": "boolean",
                    "description": "Treat query as a regular expression (default: false).",
                    "default": False,
                },
                "max_results": {
                    "type": "integer",
                    "description": "Maximum matches to return (default: 50, max: 200).",
                    "default": 50,
                },
                "workspace_path": {
                    "type": "string",
                    "description": "Optional workspace directory override.",
                },
            },
            "required": ["query"],
        },
        handler=workspace.search_code,
    )

    server.register_tool(
        name="edit_file",
        description="Edit an existing source file via exact search-and-replace while preserving line endings (CRLF/LF), returning a unified diff.",
        input_schema={
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Path to the file to edit."},
                "old_text": {
                    "type": "string",
                    "description": "Exact existing text block to replace.",
                },
                "new_text": {
                    "type": "string",
                    "description": "Replacement text block.",
                },
                "replace_all": {
                    "type": "boolean",
                    "description": "Replace every occurrence instead of requiring a single unique match.",
                    "default": False,
                },
                "workspace_path": {
                    "type": "string",
                    "description": "Optional workspace directory override.",
                },
            },
            "required": ["path", "old_text", "new_text"],
        },
        handler=workspace.edit_file,
    )

    server.register_tool(
        name="multi_edit_file",
        description="Apply multiple sequential exact search-and-replace edits to a single file atomically while preserving line endings (CRLF/LF).",
        input_schema={
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Path to the file to edit."},
                "edits": {
                    "type": "array",
                    "description": "Ordered list of {old_text, new_text, replace_all?} edits.",
                    "items": {
                        "type": "object",
                        "properties": {
                            "old_text": {"type": "string"},
                            "new_text": {"type": "string"},
                            "replace_all": {"type": "boolean", "default": False},
                        },
                        "required": ["old_text", "new_text"],
                    },
                },
                "workspace_path": {
                    "type": "string",
                    "description": "Optional workspace directory override.",
                },
            },
            "required": ["path", "edits"],
        },
        handler=workspace.multi_edit_file,
    )

    server.register_tool(
        name="write_file",
        description="Create a new file or overwrite an existing file in the workspace, returning a unified diff.",
        input_schema={
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Path to write inside the workspace."},
                "content": {"type": "string", "description": "Full UTF-8 file content."},
                "create_dirs": {
                    "type": "boolean",
                    "description": "Automatically create parent directories (default: true).",
                    "default": True,
                },
                "workspace_path": {
                    "type": "string",
                    "description": "Optional workspace directory override.",
                },
            },
            "required": ["path", "content"],
        },
        handler=workspace.write_file,
    )

    server.register_tool(
        name="delete_file",
        description="Delete a file inside the active workspace.",
        input_schema={
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Path to the file to delete."},
                "workspace_path": {
                    "type": "string",
                    "description": "Optional workspace directory override.",
                },
            },
            "required": ["path"],
        },
        handler=workspace.delete_file,
    )

    # --- Skills & Terminal Execution ---
    server.register_tool(
        name="discover_skills",
        description=(
            "Discover SKILL.md skills installed in the code folder (.agents/skills, .gemini/skills, "
            ".claude/skills, .cursor/skills, skills/) and global skill folders, including rea and codegraph."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "workspace_path": {
                    "type": "string",
                    "description": "Optional workspace directory override.",
                },
                "include_global": {
                    "type": "boolean",
                    "description": "Also scan global user skill directories (~/.agents/skills, ~/.gemini/skills, etc.).",
                    "default": True,
                },
            },
        },
        handler=skills.discover_skills,
    )

    server.register_tool(
        name="read_skill",
        description="Read the full SKILL.md instructions and bundled file list for a discovered skill (e.g., 'codegraph', 'rea').",
        input_schema={
            "type": "object",
            "properties": {
                "skill_name": {
                    "type": "string",
                    "description": "Skill name or folder name (e.g., 'codegraph', 'rea', 'reverse-engineer-anything').",
                },
                "workspace_path": {
                    "type": "string",
                    "description": "Optional workspace directory override.",
                },
                "include_global": {
                    "type": "boolean",
                    "description": "Search global skill directories too (default: true).",
                    "default": True,
                },
            },
            "required": ["skill_name"],
        },
        handler=skills.read_skill,
    )

    server.register_tool(
        name="invoke_skill_cli",
        description=(
            "Execute a skill's CLI binary (such as 'codegraph' or 'rea') or a bundled script inside "
            "the skill's scripts/ directory with cwd set to the workspace."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "skill_name": {
                    "type": "string",
                    "description": "Skill or CLI name (e.g., 'codegraph', 'rea').",
                },
                "args": {
                    "type": "string",
                    "description": "CLI arguments string (e.g., 'query UserService' or 'analyze ./app.bin').",
                    "default": "",
                },
                "workspace_path": {
                    "type": "string",
                    "description": "Optional workspace directory override.",
                },
                "timeout_seconds": {
                    "type": "integer",
                    "description": "Execution timeout in seconds (default: 120).",
                    "default": 120,
                },
            },
            "required": ["skill_name"],
        },
        handler=skills.invoke_skill_cli,
    )

    server.register_tool(
        name="run_terminal_command",
        description=(
            "Run a shell command inside the workspace directory with UTF-8 output. "
            "Supports shell selection ('auto', 'cmd', 'powershell', 'bash') for git, tests, linters, or skill CLIs."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "command": {"type": "string", "description": "Shell command to execute."},
                "cwd": {
                    "type": "string",
                    "description": "Optional relative working directory inside the workspace.",
                },
                "shell": {
                    "type": "string",
                    "enum": ["auto", "cmd", "powershell", "bash"],
                    "description": "Shell runtime to use (default: 'auto').",
                    "default": "auto",
                },
                "timeout_seconds": {
                    "type": "integer",
                    "description": "Timeout in seconds (default: 120, max: 600).",
                    "default": 120,
                },
                "env_overrides": {
                    "type": "object",
                    "description": "Optional extra environment variables for this command.",
                },
                "workspace_path": {
                    "type": "string",
                    "description": "Optional workspace directory override.",
                },
            },
            "required": ["command"],
        },
        handler=skills.run_terminal_command,
    )

    # --- MCP-to-MCP Bridge ---
    server.register_tool(
        name="discover_project_mcps",
        description=(
            "Discover downstream MCP servers configured in the project (.mcp.json, .gemini/settings.json, "
            ".cursor/mcp.json) or auto-detected skill MCP binaries (codegraph, rea) in PATH."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "workspace_path": {
                    "type": "string",
                    "description": "Optional workspace directory override.",
                }
            },
        },
        handler=bridge.discover_project_mcps,
    )

    server.register_tool(
        name="list_downstream_mcp_tools",
        description=(
            "Connect to a downstream stdio MCP server (e.g., codegraph or rea by server_name or command/args) "
            "and list all tools it exposes."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "server_name": {
                    "type": "string",
                    "description": "Server name from discover_project_mcps (e.g., 'codegraph', 'rea').",
                },
                "command": {
                    "type": "string",
                    "description": "Executable command if launching a custom stdio MCP server directly.",
                },
                "args": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Command arguments (e.g., ['serve', '--mcp']).",
                },
                "cwd": {"type": "string", "description": "Optional working directory relative to workspace."},
                "env": {"type": "object", "description": "Optional environment variables."},
                "workspace_path": {
                    "type": "string",
                    "description": "Optional workspace directory override.",
                },
            },
        },
        handler=bridge.list_tools,
    )

    server.register_tool(
        name="call_downstream_mcp_tool",
        description=(
            "Call a tool on a downstream stdio MCP server (such as codegraph or rea MCP) through the bridge."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "tool_name": {"type": "string", "description": "Name of the tool on the downstream MCP server."},
                "arguments": {
                    "type": "object",
                    "description": "JSON arguments object for the downstream tool.",
                },
                "server_name": {
                    "type": "string",
                    "description": "Server name from discover_project_mcps (e.g., 'codegraph', 'rea').",
                },
                "command": {
                    "type": "string",
                    "description": "Executable command if calling a custom stdio MCP server directly.",
                },
                "args": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Command arguments for the downstream MCP server.",
                },
                "cwd": {"type": "string", "description": "Optional working directory relative to workspace."},
                "env": {"type": "object", "description": "Optional environment variables."},
                "workspace_path": {
                    "type": "string",
                    "description": "Optional workspace directory override.",
                },
            },
            "required": ["tool_name"],
        },
        handler=bridge.call_tool,
    )

    server.register_tool(
        name="close_downstream_mcp",
        description="Close one or all pooled downstream MCP server subprocesses.",
        input_schema={
            "type": "object",
            "properties": {
                "session_key": {
                    "type": "string",
                    "description": "Optional session_key to close; omit to close all sessions.",
                }
            },
        },
        handler=bridge.close_sessions,
    )

    # --- Expose discovered AGENTS.md and SKILL.md files as MCP Resources ---
    def list_skill_resources() -> list[dict[str, Any]]:
        if workspace.active_workspace is None:
            return []
        resources: list[dict[str, Any]] = []
        for doc in workspace.load_agent_instructions():
            resources.append(
                {
                    "uri": f"workspace://instructions/{doc['path']}",
                    "name": f"Project Instructions: {doc['path']}",
                    "description": f"Project agent instructions from {doc['path']}",
                    "mimeType": "text/markdown",
                }
            )
        found = skills.discover_skills()["skills"]
        for s in found:
            resources.append(
                {
                    "uri": f"skill://{s['name']}",
                    "name": f"Skill: {s['name']}",
                    "description": s.get("description") or f"SKILL.md from {s['skill_file']}",
                    "mimeType": "text/markdown",
                }
            )
        return resources

    def read_skill_resource(uri: str) -> str:
        instr_prefix = "workspace://instructions/"
        if uri.startswith(instr_prefix):
            fname = uri[len(instr_prefix) :]
            for doc in workspace.load_agent_instructions():
                if doc["path"].lower() == fname.lower():
                    return doc["content"]
            raise ValueError(f"Instruction file not found: '{fname}'")
        prefix = "skill://"
        skill_name = uri[len(prefix) :] if uri.startswith(prefix) else uri
        return skills.read_skill(skill_name)["content"]

    server.set_resource_handlers(list_skill_resources, read_skill_resource)
    return server, workspace, skills, bridge


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Gemini Local Workspace & Skill Bridge MCP Server"
    )
    parser.add_argument(
        "--transport",
        choices=["stdio", "http"],
        default=os.environ.get("MCP_TRANSPORT", "stdio"),
        help="Transport protocol: stdio (default for Gemini CLI) or http (Streamable HTTP).",
    )
    parser.add_argument(
        "--host",
        default=os.environ.get("MCP_HOST", "127.0.0.1"),
        help="Host for Streamable HTTP mode (default: 127.0.0.1).",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=int(os.environ.get("MCP_PORT", "8765")),
        help="Port for Streamable HTTP mode (default: 8765).",
    )
    parser.add_argument(
        "--auth-token",
        default=os.environ.get("MCP_AUTH_TOKEN", ""),
        help="Optional secret token for HTTP mode (allows /mcp/<token> or Authorization: Bearer <token>).",
    )
    parser.add_argument(
        "--workspace",
        default=os.environ.get("MCP_DEFAULT_WORKSPACE"),
        help="Optional default workspace directory to activate on startup.",
    )
    parser.add_argument(
        "--allowed-roots",
        default=os.environ.get("MCP_ALLOWED_ROOTS", ""),
        help="Optional comma-separated list of allowed root directories for security.",
    )
    parser.add_argument(
        "--db-path",
        default=os.environ.get("MCP_DB_PATH", DEFAULT_DB_PATH),
        help="SQLite file path for persisting dashboard activity logs (use ':memory:' to disable persistence).",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    allowed = [p.strip() for p in args.allowed_roots.split(",") if p.strip()]
    server, _, _, _ = build_server(
        initial_workspace=args.workspace,
        allowed_roots=allowed or None,
        db_path=args.db_path,
    )
    if args.transport == "http":
        server.run_http(
            host=args.host,
            port=args.port,
            auth_token=args.auth_token or None,
        )
    else:
        server.run_stdio()


if __name__ == "__main__":
    main()
