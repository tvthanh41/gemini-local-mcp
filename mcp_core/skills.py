"""Skill discovery (SKILL.md), terminal execution, and CLI fallback runner."""

from __future__ import annotations

import os
import re
import shlex
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

from .workspace import WorkspaceError, WorkspaceManager

# Standard directories where coding-agent skills (including rea, codegraph, etc.) live.
PROJECT_SKILL_DIRS = [
    ".agents/skills",
    ".gemini/skills",
    ".claude/skills",
    ".cursor/skills",
    "skills",
]

GLOBAL_SKILL_DIRS = [
    "~/.agents/skills",
    "~/.gemini/skills",
    "~/.claude/skills",
    "~/.cursor/skills",
]

# Known skill aliases -> CLI binaries and typical MCP start commands.
KNOWN_SKILL_HINTS: dict[str, dict[str, Any]] = {
    "codegraph": {
        "cli_binary": "codegraph",
        "mcp_command": ["codegraph", "serve", "--mcp"],
        "common_cli_commands": [
            "codegraph init",
            "codegraph query <symbol>",
            "codegraph explore <symbol>",
            "codegraph impact <symbol>",
            "codegraph affected",
        ],
    },
    "rea": {
        "cli_binary": "rea",
        "mcp_command": ["rea", "mcp"],
        "common_cli_commands": [
            "rea doctor",
            "rea analyze <target>",
            "rea decompile <target>",
        ],
    },
    "reverse-engineer-anything": {
        "cli_binary": "rea",
        "mcp_command": ["rea", "mcp"],
        "common_cli_commands": [
            "rea doctor",
            "rea analyze <target>",
            "rea decompile <target>",
        ],
    },
}

# Patterns blocked in terminal execution to prevent catastrophic host damage.
DANGEROUS_COMMAND_PATTERNS = [
    re.compile(r"\brm\s+-[a-zA-Z]*r[a-zA-Z]*f[a-zA-Z]*\s+/\s*$"),
    re.compile(r"\brm\s+-[a-zA-Z]*f[a-zA-Z]*r[a-zA-Z]*\s+/\s*$"),
    re.compile(r"\bmkfs\.[a-z0-9]+\b"),
    re.compile(r":\(\)\s*\{\s*:\s*\|\s*:\s*&\s*\}\s*;\s*:"),
    re.compile(r"\bdd\s+if=/dev/(zero|random)\s+of=/dev/sd"),
]


def _parse_frontmatter(markdown_text: str) -> tuple[dict[str, str], str]:
    """Extract simple YAML frontmatter (key: value) from SKILL.md without external deps."""
    lines = markdown_text.splitlines()
    if not lines or lines[0].strip() != "---":
        return {}, markdown_text
    meta: dict[str, str] = {}
    end_idx = -1
    for i in range(1, len(lines)):
        if lines[i].strip() == "---":
            end_idx = i
            break
        if ":" in lines[i]:
            key, val = lines[i].split(":", 1)
            meta[key.strip().lower()] = val.strip().strip("'\"")
    if end_idx == -1:
        return {}, markdown_text
    body = "\n".join(lines[end_idx + 1 :]).strip()
    return meta, body


def _wrap_windows_cmd(cmd_list: list[str]) -> list[str]:
    """Wrap .cmd/.bat binaries via cmd.exe /c on Windows for reliable execution."""
    if os.name == "nt" and cmd_list and cmd_list[0].lower().endswith((".cmd", ".bat")):
        return ["cmd.exe", "/c", *cmd_list]
    return cmd_list


class SkillManager:
    """Discovers project/global skills and executes skill CLIs or terminal commands."""

    def __init__(self, workspace: WorkspaceManager) -> None:
        self.workspace = workspace

    def _iter_skill_files(
        self, ws: Path, include_global: bool = True
    ) -> list[tuple[str, Path]]:
        found: list[tuple[str, Path]] = []
        seen: set[Path] = set()

        roots: list[tuple[str, Path]] = [
            ("project", ws / rel) for rel in PROJECT_SKILL_DIRS
        ]
        if include_global:
            for g in GLOBAL_SKILL_DIRS:
                roots.append(("global", Path(g).expanduser()))

        for scope, base_dir in roots:
            if not base_dir.exists() or not base_dir.is_dir():
                continue
            base_depth = len(base_dir.parts)
            for root_str, dirs, filenames in os.walk(base_dir):
                cur = Path(root_str)
                dirs[:] = [
                    d
                    for d in sorted(dirs)
                    if d not in (".git", "node_modules", "__pycache__", ".venv", "venv", "dist", "build")
                    and (len(cur.parts) - base_depth) < 3
                ]
                if "SKILL.md" in filenames:
                    resolved = (cur / "SKILL.md").resolve()
                    if resolved not in seen:
                        seen.add(resolved)
                        found.append((scope, resolved))
        return found

    def discover_skills(
        self,
        workspace_path: str | None = None,
        include_global: bool = True,
    ) -> dict[str, Any]:
        ws = self.workspace.resolve_workspace(workspace_path)
        skills: list[dict[str, Any]] = []

        for scope, skill_md in self._iter_skill_files(ws, include_global=include_global):
            try:
                raw = skill_md.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            meta, _ = _parse_frontmatter(raw)
            folder_name = skill_md.parent.name
            name = meta.get("name") or folder_name
            desc = meta.get("description", "")

            hint = KNOWN_SKILL_HINTS.get(name.lower()) or KNOWN_SKILL_HINTS.get(
                folder_name.lower()
            )
            cli_binary = hint["cli_binary"] if hint else name.lower()
            cli_path = shutil.which(cli_binary)

            scripts_dir = skill_md.parent / "scripts"
            local_scripts = (
                sorted(p.name for p in scripts_dir.iterdir() if p.is_file())
                if scripts_dir.exists() and scripts_dir.is_dir()
                else []
            )

            entry: dict[str, Any] = {
                "name": name,
                "folder": folder_name,
                "scope": scope,
                "description": desc,
                "skill_file": str(skill_md),
                "cli_binary": cli_binary,
                "cli_available": bool(cli_path),
                "cli_path": cli_path,
                "local_scripts": local_scripts,
            }
            if hint:
                entry["suggested_mcp_command"] = hint["mcp_command"]
                entry["common_cli_commands"] = hint["common_cli_commands"]
            skills.append(entry)

        # Also check well-known CLIs in PATH even if SKILL.md isn't installed in the folder yet.
        detected_binaries = {
            bin_name: shutil.which(bin_name)
            for bin_name in ("codegraph", "rea")
            if shutil.which(bin_name)
        }

        return {
            "workspace": str(ws),
            "skill_count": len(skills),
            "skills": skills,
            "detected_known_clis": detected_binaries,
        }

    def read_skill(
        self,
        skill_name: str,
        workspace_path: str | None = None,
        include_global: bool = True,
    ) -> dict[str, Any]:
        ws = self.workspace.resolve_workspace(workspace_path)
        needle = skill_name.strip().lower()
        candidates = self.discover_skills(
            workspace_path=str(ws), include_global=include_global
        )["skills"]

        match: dict[str, Any] | None = None
        for item in candidates:
            if (
                item["name"].lower() == needle
                or item["folder"].lower() == needle
                or (needle == "rea" and "reverse-engineer" in item["folder"].lower())
            ):
                match = item
                break
        if match is None:
            for item in candidates:
                if needle in item["name"].lower() or needle in item["folder"].lower():
                    match = item
                    break

        if match is None:
            available = [s["name"] for s in candidates]
            raise WorkspaceError(
                f"Skill '{skill_name}' not found in '{ws}'. Available skills: {available}"
            )

        skill_path = Path(match["skill_file"])
        content = skill_path.read_text(encoding="utf-8", errors="replace")
        sibling_files = sorted(
            str(p.relative_to(skill_path.parent))
            for p in skill_path.parent.rglob("*")
            if p.is_file() and p != skill_path
        )
        return {
            **match,
            "bundled_files": sibling_files[:100],
            "content": content,
        }

    def run_terminal_command(
        self,
        command: str,
        cwd: str | None = None,
        timeout_seconds: int = 120,
        env_overrides: dict[str, str] | None = None,
        workspace_path: str | None = None,
        shell: str = "auto",
    ) -> dict[str, Any]:
        if not command or not command.strip():
            raise WorkspaceError("Command cannot be empty.")

        for pattern in DANGEROUS_COMMAND_PATTERNS:
            if pattern.search(command):
                raise WorkspaceError(
                    f"Blocked potentially destructive command: '{command}'"
                )

        ws = self.workspace.require_workspace_initialized(workspace_path)
        if cwd:
            _, run_dir = self.workspace.resolve_file_path(cwd, str(ws))
        else:
            run_dir = ws

        timeout_seconds = max(1, min(int(timeout_seconds), 600))
        env = os.environ.copy()
        env.setdefault("PYTHONIOENCODING", "utf-8")
        env.setdefault("PYTHONUTF8", "1")
        env.setdefault("GIT_TERMINAL_PROMPT", "0")
        if env_overrides:
            env.update({str(k): str(v) for k, v in env_overrides.items()})

        shell_mode = (shell or "auto").strip().lower()
        run_args: str | list[str]
        use_shell = True

        if shell_mode == "powershell":
            ps_bin = shutil.which("pwsh") or shutil.which("powershell") or "powershell"
            utf8_prefix = "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; "
            run_args = [ps_bin, "-NoProfile", "-Command", utf8_prefix + command]
            use_shell = False
        elif shell_mode == "bash":
            bash_bin = shutil.which("bash")
            if not bash_bin:
                raise WorkspaceError("Requested shell 'bash' was not found in PATH.")
            run_args = [bash_bin, "-lc", command]
            use_shell = False
        elif shell_mode == "cmd" and os.name == "nt":
            run_args = ["cmd.exe", "/d", "/c", command]
            use_shell = False
        else:
            run_args = command
            use_shell = True

        try:
            proc = subprocess.run(
                run_args,
                shell=use_shell,
                cwd=str(run_dir),
                env=env,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout_seconds,
                check=False,
            )
            return {
                "workspace": str(ws),
                "cwd": str(run_dir),
                "shell": shell_mode,
                "command": command,
                "exit_code": proc.returncode,
                "stdout": proc.stdout[-20000:],
                "stderr": proc.stderr[-10000:],
                "timed_out": False,
            }
        except subprocess.TimeoutExpired as exc:
            out_str = (
                exc.stdout.decode("utf-8", errors="replace")
                if isinstance(exc.stdout, bytes)
                else (exc.stdout or "")
            )
            return {
                "workspace": str(ws),
                "cwd": str(run_dir),
                "shell": shell_mode,
                "command": command,
                "exit_code": -1,
                "stdout": out_str[-10000:],
                "stderr": f"Command timed out after {timeout_seconds}s.",
                "timed_out": True,
            }

    def invoke_skill_cli(
        self,
        skill_name: str,
        args: list[str] | str = "",
        workspace_path: str | None = None,
        timeout_seconds: int = 120,
    ) -> dict[str, Any]:
        """Run a skill's CLI binary (e.g., codegraph, rea) or bundled script via terminal."""
        ws = self.workspace.require_workspace_initialized(workspace_path)
        needle = skill_name.strip().lower()
        hint = KNOWN_SKILL_HINTS.get(needle)
        binary = hint["cli_binary"] if hint else needle

        arg_list = shlex.split(args) if isinstance(args, str) else [str(a) for a in args]

        resolved_bin = shutil.which(binary)
        cmd_list: list[str] | None = None

        if resolved_bin:
            cmd_list = _wrap_windows_cmd([resolved_bin, *arg_list])
        else:
            # Fallback: look for a bundled script inside the skill folder.
            try:
                skill_info = self.read_skill(skill_name, workspace_path=str(ws))
                skill_dir = Path(skill_info["skill_file"]).parent
                scripts_dir = skill_dir / "scripts"
                if scripts_dir.exists() and arg_list:
                    script_candidate = scripts_dir / arg_list[0]
                    if script_candidate.exists() and script_candidate.is_file():
                        if script_candidate.suffix == ".py":
                            cmd_list = [sys.executable, str(script_candidate), *arg_list[1:]]
                        elif script_candidate.suffix in (".sh", ".bash"):
                            cmd_list = ["bash", str(script_candidate), *arg_list[1:]]
                        elif script_candidate.suffix in (".js", ".mjs"):
                            cmd_list = ["node", str(script_candidate), *arg_list[1:]]
                        else:
                            cmd_list = _wrap_windows_cmd(
                                [str(script_candidate), *arg_list[1:]]
                            )
            except WorkspaceError:
                pass

        if cmd_list is None:
            raise WorkspaceError(
                f"CLI binary '{binary}' for skill '{skill_name}' was not found in PATH "
                "and no matching bundled script was found. Install the CLI or use "
                "'run_terminal_command' / 'call_downstream_mcp_tool'."
            )

        timeout_seconds = max(1, min(int(timeout_seconds), 600))
        env = os.environ.copy()
        env.setdefault("PYTHONIOENCODING", "utf-8")
        env.setdefault("PYTHONUTF8", "1")
        env.setdefault("GIT_TERMINAL_PROMPT", "0")
        proc = subprocess.run(
            cmd_list,
            cwd=str(ws),
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_seconds,
            check=False,
        )
        return {
            "workspace": str(ws),
            "skill": skill_name,
            "command": cmd_list,
            "exit_code": proc.returncode,
            "stdout": proc.stdout[-20000:],
            "stderr": proc.stderr[-10000:],
        }
