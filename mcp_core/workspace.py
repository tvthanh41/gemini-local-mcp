"""Workspace management and safe file read/search/edit operations."""

from __future__ import annotations

import difflib
import fnmatch
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

DEFAULT_IGNORE_DIRS = {
    ".git",
    ".codegraph",
    "node_modules",
    "__pycache__",
    ".venv",
    "venv",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    "dist",
    "build",
    ".next",
    ".nuxt",
    "target",
    ".idea",
    ".vscode",
}

DEFAULT_IGNORE_FILES = {
    "package-lock.json",
    "yarn.lock",
    "pnpm-lock.yaml",
}


class WorkspaceError(ValueError):
    """Raised when a workspace or file path operation is invalid or disallowed."""


def _detect_newline(raw_text: str) -> str:
    """Detect whether a text file primarily uses CRLF or LF line endings."""
    crlf_count = raw_text.count("\r\n")
    lf_only_count = raw_text.count("\n") - crlf_count
    return "\r\n" if crlf_count > lf_only_count else "\n"


def _normalize_to_newline(text: str, newline: str) -> str:
    """Normalize any line endings in text to the target newline style."""
    normalized = text.replace("\r\n", "\n")
    return normalized.replace("\n", "\r\n") if newline == "\r\n" else normalized


class WorkspaceManager:
    """Manages active workspace root and enforces safe file access."""

    def __init__(
        self,
        initial_workspace: str | None = None,
        allowed_roots: list[str] | None = None,
    ) -> None:
        self.allowed_roots: list[Path] = []
        if allowed_roots:
            for root in allowed_roots:
                if root.strip():
                    self.allowed_roots.append(Path(root).expanduser().resolve())
        self._active_workspace: Path | None = None
        self._initialized_workspaces: set[Path] = set()
        if initial_workspace:
            self.set_workspace(initial_workspace)

    @property
    def active_workspace(self) -> Path | None:
        return self._active_workspace

    def _check_allowed(self, target: Path) -> None:
        if not self.allowed_roots:
            return
        for root in self.allowed_roots:
            try:
                target.relative_to(root)
                return
            except ValueError:
                continue
        allowed_str = ", ".join(str(r) for r in self.allowed_roots)
        raise WorkspaceError(
            f"Access denied: '{target}' is outside ALLOWED_ROOTS ({allowed_str})."
        )

    def set_workspace(self, path: str) -> Path:
        resolved = Path(path).expanduser().resolve()
        if not resolved.exists():
            raise WorkspaceError(f"Directory does not exist: '{resolved}'")
        if not resolved.is_dir():
            raise WorkspaceError(f"Path is not a directory: '{resolved}'")
        self._check_allowed(resolved)
        self._active_workspace = resolved
        self._initialized_workspaces.add(resolved)
        return resolved

    def is_workspace_initialized(self, workspace_path: str | None = None) -> bool:
        ws = self.resolve_workspace(workspace_path)
        return ws in self._initialized_workspaces

    def require_workspace_initialized(self, workspace_path: str | None = None) -> Path:
        ws = self.resolve_workspace(workspace_path)
        if ws not in self._initialized_workspaces:
            raise WorkspaceError(
                f"Workspace '{ws}' has not been initialized in this session. "
                f"You MUST call set_workspace(path='{ws}') first to read mandatory project rules "
                "(AGENTS.md / GEMINI.md / .agents/rules) before modifying files or running commands."
            )
        return ws

    def resolve_workspace(self, workspace_path: str | None = None) -> Path:
        if workspace_path:
            resolved = Path(workspace_path).expanduser().resolve()
            if not resolved.exists() or not resolved.is_dir():
                raise WorkspaceError(f"Workspace directory not found: '{resolved}'")
            self._check_allowed(resolved)
            return resolved
        if self._active_workspace is None:
            raise WorkspaceError(
                "No workspace set. Call 'set_workspace' with the target directory "
                "or pass 'workspace_path' directly."
            )
        return self._active_workspace

    def resolve_file_path(
        self,
        rel_or_abs_path: str,
        workspace_path: str | None = None,
    ) -> tuple[Path, Path]:
        ws = self.resolve_workspace(workspace_path)
        raw = Path(rel_or_abs_path).expanduser()
        candidate = raw.resolve() if raw.is_absolute() else (ws / raw).resolve()
        try:
            candidate.relative_to(ws)
        except ValueError as exc:
            raise WorkspaceError(
                f"Path '{rel_or_abs_path}' resolves outside workspace '{ws}'."
            ) from exc
        self._check_allowed(candidate)
        return ws, candidate

    def list_directory(
        self,
        path: str = ".",
        max_depth: int = 2,
        include_hidden: bool = False,
        workspace_path: str | None = None,
    ) -> dict[str, Any]:
        ws, target = self.resolve_file_path(path, workspace_path)
        if not target.exists():
            raise WorkspaceError(f"Path not found: '{target}'")
        if not target.is_dir():
            raise WorkspaceError(f"Path is not a directory: '{target}'")

        max_depth = max(1, min(int(max_depth), 6))
        entries: list[dict[str, Any]] = []
        max_entries = 500
        truncated = False

        def _walk(current: Path, depth: int) -> None:
            nonlocal truncated
            if depth > max_depth or truncated:
                return
            try:
                children = sorted(
                    current.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower())
                )
            except PermissionError:
                return
            for child in children:
                if len(entries) >= max_entries:
                    truncated = True
                    return
                name = child.name
                if not include_hidden and name.startswith("."):
                    continue
                if child.is_dir() and name in DEFAULT_IGNORE_DIRS:
                    continue
                rel = str(child.relative_to(ws))
                item: dict[str, Any] = {
                    "path": rel,
                    "type": "dir" if child.is_dir() else "file",
                }
                if child.is_file():
                    try:
                        item["size_bytes"] = child.stat().st_size
                    except OSError:
                        pass
                entries.append(item)
                if child.is_dir() and depth < max_depth:
                    _walk(child, depth + 1)

        _walk(target, 1)
        result: dict[str, Any] = {
            "workspace": str(ws),
            "directory": str(target.relative_to(ws)) if target != ws else ".",
            "count": len(entries),
            "truncated": truncated,
            "entries": entries,
        }
        if ws not in self._initialized_workspaces:
            result["warning"] = (
                f"Workspace '{ws}' is not initialized yet. Call set_workspace('{ws}') "
                "before editing files or running commands."
            )
            result["agent_instructions"] = self.load_agent_instructions(str(ws))
        return result

    def read_file(
        self,
        path: str,
        start_line: int = 1,
        end_line: int = 250,
        workspace_path: str | None = None,
    ) -> dict[str, Any]:
        ws, target = self.resolve_file_path(path, workspace_path)
        if not target.exists():
            raise WorkspaceError(f"File not found: '{target}'")
        if not target.is_file():
            raise WorkspaceError(f"Not a file: '{target}'")

        start_line = max(1, int(start_line))
        end_line = max(start_line, int(end_line))
        if end_line - start_line > 1000:
            end_line = start_line + 1000

        raw_bytes = target.read_bytes()
        if b"\x00" in raw_bytes[:4096]:
            raise WorkspaceError(f"Binary file cannot be read as text: '{target.name}'")

        text = raw_bytes.decode("utf-8", errors="replace")
        lines = text.splitlines()
        total_lines = len(lines)
        slice_lines = lines[start_line - 1 : end_line]
        numbered = "\n".join(
            f"{idx}: {line}"
            for idx, line in enumerate(slice_lines, start=start_line)
        )
        result: dict[str, Any] = {
            "workspace": str(ws),
            "path": str(target.relative_to(ws)),
            "total_lines": total_lines,
            "start_line": start_line,
            "end_line": min(end_line, total_lines),
            "has_more": end_line < total_lines,
            "content": numbered,
        }
        if ws not in self._initialized_workspaces:
            result["warning"] = (
                f"Workspace '{ws}' is not initialized yet. Call set_workspace('{ws}') "
                "before editing files or running commands."
            )
            result["agent_instructions"] = self.load_agent_instructions(str(ws))
        return result

    def write_file(
        self,
        path: str,
        content: str,
        create_dirs: bool = True,
        workspace_path: str | None = None,
    ) -> dict[str, Any]:
        ws, target = self.resolve_file_path(path, workspace_path)
        self.require_workspace_initialized(str(ws))
        if target.exists() and target.is_dir():
            raise WorkspaceError(f"Cannot overwrite directory with file: '{target}'")
        if create_dirs:
            target.parent.mkdir(parents=True, exist_ok=True)

        existed = target.exists()
        old_raw = ""
        newline = "\n"
        if existed:
            old_raw = target.read_bytes().decode("utf-8", errors="replace")
            newline = _detect_newline(old_raw)

        final_content = _normalize_to_newline(content, newline) if existed else content
        target.write_bytes(final_content.encode("utf-8"))

        diff_lines = list(
            difflib.unified_diff(
                old_raw.replace("\r\n", "\n").splitlines(keepends=True),
                final_content.replace("\r\n", "\n").splitlines(keepends=True),
                fromfile=f"a/{target.relative_to(ws)}",
                tofile=f"b/{target.relative_to(ws)}",
                n=3,
            )
        )
        diff_text = "".join(diff_lines[:200])
        return {
            "workspace": str(ws),
            "path": str(target.relative_to(ws)),
            "action": "updated" if existed else "created",
            "bytes_written": len(final_content.encode("utf-8")),
            "diff": diff_text,
        }

    def edit_file(
        self,
        path: str,
        old_text: str,
        new_text: str,
        replace_all: bool = False,
        workspace_path: str | None = None,
    ) -> dict[str, Any]:
        ws, target = self.resolve_file_path(path, workspace_path)
        self.require_workspace_initialized(str(ws))
        if not target.exists() or not target.is_file():
            raise WorkspaceError(f"File not found: '{target}'")
        if not old_text:
            raise WorkspaceError("'old_text' cannot be empty.")

        raw_original = target.read_bytes().decode("utf-8")
        newline = _detect_newline(raw_original)
        norm_original = raw_original.replace("\r\n", "\n")
        norm_old = old_text.replace("\r\n", "\n")
        norm_new = new_text.replace("\r\n", "\n")

        occurrences = norm_original.count(norm_old)
        if occurrences == 0:
            raise WorkspaceError(
                f"'old_text' not found in '{target.relative_to(ws)}'. "
                "Read the file first to ensure exact whitespace and line matching."
            )
        if occurrences > 1 and not replace_all:
            raise WorkspaceError(
                f"'old_text' matched {occurrences} times in '{target.relative_to(ws)}'. "
                "Provide more surrounding context or set replace_all=true."
            )

        norm_updated = (
            norm_original.replace(norm_old, norm_new)
            if replace_all
            else norm_original.replace(norm_old, norm_new, 1)
        )
        final_updated = _normalize_to_newline(norm_updated, newline)
        target.write_bytes(final_updated.encode("utf-8"))

        diff_lines = list(
            difflib.unified_diff(
                norm_original.splitlines(keepends=True),
                norm_updated.splitlines(keepends=True),
                fromfile=f"a/{target.relative_to(ws)}",
                tofile=f"b/{target.relative_to(ws)}",
                n=3,
            )
        )
        return {
            "workspace": str(ws),
            "path": str(target.relative_to(ws)),
            "replacements": occurrences if replace_all else 1,
            "line_ending": "CRLF" if newline == "\r\n" else "LF",
            "diff": "".join(diff_lines[:200]),
        }

    def multi_edit_file(
        self,
        path: str,
        edits: list[dict[str, Any]],
        workspace_path: str | None = None,
    ) -> dict[str, Any]:
        """Apply multiple sequential exact search-and-replace edits to one file atomically."""
        ws, target = self.resolve_file_path(path, workspace_path)
        self.require_workspace_initialized(str(ws))
        if not target.exists() or not target.is_file():
            raise WorkspaceError(f"File not found: '{target}'")
        if not isinstance(edits, list) or not edits:
            raise WorkspaceError("'edits' must be a non-empty list of {old_text, new_text} objects.")

        raw_original = target.read_bytes().decode("utf-8")
        newline = _detect_newline(raw_original)
        norm_original = raw_original.replace("\r\n", "\n")
        working = norm_original
        total_replacements = 0

        for idx, item in enumerate(edits, start=1):
            if not isinstance(item, dict):
                raise WorkspaceError(f"Edit #{idx} must be an object with 'old_text' and 'new_text'.")
            old_text = item.get("old_text")
            new_text = item.get("new_text")
            replace_all = bool(item.get("replace_all", False))
            if not isinstance(old_text, str) or not old_text:
                raise WorkspaceError(f"Edit #{idx}: 'old_text' must be a non-empty string.")
            if not isinstance(new_text, str):
                raise WorkspaceError(f"Edit #{idx}: 'new_text' must be a string.")

            norm_old = old_text.replace("\r\n", "\n")
            norm_new = new_text.replace("\r\n", "\n")
            occurrences = working.count(norm_old)
            if occurrences == 0:
                raise WorkspaceError(
                    f"Edit #{idx}: 'old_text' not found in '{target.relative_to(ws)}'. No changes were written."
                )
            if occurrences > 1 and not replace_all:
                raise WorkspaceError(
                    f"Edit #{idx}: 'old_text' matched {occurrences} times. "
                    "Provide more context or set replace_all=true. No changes were written."
                )
            working = (
                working.replace(norm_old, norm_new)
                if replace_all
                else working.replace(norm_old, norm_new, 1)
            )
            total_replacements += occurrences if replace_all else 1

        final_updated = _normalize_to_newline(working, newline)
        target.write_bytes(final_updated.encode("utf-8"))

        diff_lines = list(
            difflib.unified_diff(
                norm_original.splitlines(keepends=True),
                working.splitlines(keepends=True),
                fromfile=f"a/{target.relative_to(ws)}",
                tofile=f"b/{target.relative_to(ws)}",
                n=3,
            )
        )
        return {
            "workspace": str(ws),
            "path": str(target.relative_to(ws)),
            "edits_applied": len(edits),
            "total_replacements": total_replacements,
            "line_ending": "CRLF" if newline == "\r\n" else "LF",
            "diff": "".join(diff_lines[:250]),
        }

    def delete_file(
        self,
        path: str,
        workspace_path: str | None = None,
    ) -> dict[str, Any]:
        ws, target = self.resolve_file_path(path, workspace_path)
        self.require_workspace_initialized(str(ws))
        if target == ws:
            raise WorkspaceError("Refusing to delete workspace root directory.")
        if not target.exists():
            raise WorkspaceError(f"File not found: '{target}'")
        if target.is_dir():
            raise WorkspaceError(
                f"'{target}' is a directory. Use run_terminal_command if directory removal is intended."
            )
        rel = str(target.relative_to(ws))
        target.unlink()
        return {"workspace": str(ws), "deleted": rel}

    def search_code(
        self,
        query: str,
        path: str = ".",
        file_glob: str = "",
        is_regex: bool = False,
        max_results: int = 50,
        workspace_path: str | None = None,
    ) -> dict[str, Any]:
        ws, target = self.resolve_file_path(path, workspace_path)
        if not target.exists():
            raise WorkspaceError(f"Search path not found: '{target}'")

        max_results = max(1, min(int(max_results), 200))
        rg_bin = shutil.which("rg")
        if rg_bin:
            return self._search_with_ripgrep(
                rg_bin, ws, target, query, file_glob, is_regex, max_results
            )
        return self._search_with_python(ws, target, query, file_glob, is_regex, max_results)

    def _search_with_ripgrep(
        self,
        rg_bin: str,
        ws: Path,
        target: Path,
        query: str,
        file_glob: str,
        is_regex: bool,
        max_results: int,
    ) -> dict[str, Any]:
        cmd = [rg_bin, "--line-number", "--no-heading", "--color", "never"]
        if not is_regex:
            cmd.append("--fixed-strings")
        if file_glob:
            cmd.extend(["--glob", file_glob])
        for ignored in sorted(DEFAULT_IGNORE_DIRS):
            cmd.extend(["--glob", f"!{ignored}/**"])
        for ignored_file in sorted(DEFAULT_IGNORE_FILES):
            cmd.extend(["--glob", f"!{ignored_file}"])
        cmd.extend(["--", query, str(target)])

        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
            check=False,
        )
        matches: list[dict[str, Any]] = []
        for line in proc.stdout.splitlines():
            parts = line.split(":", 2)
            if len(parts) < 3:
                continue
            file_str, line_no, text = parts
            try:
                rel = Path(file_str).resolve().relative_to(ws).as_posix()
            except ValueError:
                rel = file_str
            matches.append(
                {"path": rel, "line": int(line_no), "text": text.strip()[:300]}
            )
            if len(matches) >= max_results:
                break

        return {
            "workspace": str(ws),
            "engine": "ripgrep",
            "query": query,
            "count": len(matches),
            "matches": matches,
        }

    def _search_with_python(
        self,
        ws: Path,
        target: Path,
        query: str,
        file_glob: str,
        is_regex: bool,
        max_results: int,
    ) -> dict[str, Any]:
        pattern = re.compile(query) if is_regex else None
        matches: list[dict[str, Any]] = []

        files: list[Path] = []
        if target.is_file():
            files.append(target)
        else:
            for root, dirs, filenames in os.walk(target):
                dirs[:] = [d for d in dirs if d not in DEFAULT_IGNORE_DIRS]
                for fname in filenames:
                    if fname in DEFAULT_IGNORE_FILES:
                        continue
                    if file_glob and not fnmatch.fnmatch(fname, file_glob):
                        continue
                    files.append(Path(root) / fname)

        for file_path in files:
            if len(matches) >= max_results:
                break
            try:
                raw = file_path.read_bytes()
                if b"\x00" in raw[:2048] or len(raw) > 2 * 1024 * 1024:
                    continue
                text = raw.decode("utf-8", errors="replace")
            except OSError:
                continue
            rel = file_path.resolve().relative_to(ws).as_posix()
            for idx, line in enumerate(text.splitlines(), start=1):
                hit = bool(pattern.search(line)) if pattern else (query in line)
                if hit:
                    matches.append(
                        {"path": rel, "line": idx, "text": line.strip()[:300]}
                    )
                    if len(matches) >= max_results:
                        break

        return {
            "workspace": str(ws),
            "engine": "python",
            "query": query,
            "count": len(matches),
            "matches": matches,
        }

    def load_agent_instructions(
        self,
        workspace_path: str | None = None,
        max_chars_per_file: int = 24000,
        max_total_chars: int = 64000,
    ) -> list[dict[str, Any]]:
        """Auto-detect and read project instruction & rule files (AGENTS.md, GEMINI.md, CLAUDE.md, .agents/rules, etc.)."""
        ws = self.resolve_workspace(workspace_path)
        root_priority = ("agents.md", "gemini.md", "claude.md", ".cursorrules")
        found_by_lower: dict[str, Path] = {}
        try:
            for child in ws.iterdir():
                if child.is_file():
                    lower = child.name.lower()
                    if lower in root_priority and lower not in found_by_lower:
                        found_by_lower[lower] = child
        except OSError:
            return []

        candidate_files: list[Path] = []
        seen: set[Path] = set()

        for target_lower in root_priority:
            fp = found_by_lower.get(target_lower)
            if fp and fp.resolve() not in seen:
                seen.add(fp.resolve())
                candidate_files.append(fp)

        # Also check standard rule directories and GitHub Copilot instructions
        single_rel_candidates = [".github/copilot-instructions.md"]
        for rel in single_rel_candidates:
            fp = ws / rel
            if fp.exists() and fp.is_file() and fp.resolve() not in seen:
                seen.add(fp.resolve())
                candidate_files.append(fp)

        rule_dirs = [".agents/rules", ".gemini/rules", ".cursor/rules"]
        for rel_dir in rule_dirs:
            rdir = ws / rel_dir
            if not rdir.exists() or not rdir.is_dir():
                continue
            for fp in sorted(rdir.rglob("*")):
                if (
                    fp.is_file()
                    and fp.suffix.lower() in (".md", ".mdc", ".txt")
                    and fp.resolve() not in seen
                ):
                    seen.add(fp.resolve())
                    candidate_files.append(fp)

        results: list[dict[str, Any]] = []
        total_chars = 0
        for file_path in candidate_files:
            if total_chars >= max_total_chars:
                break
            try:
                content = file_path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            remaining = max_total_chars - total_chars
            cap = min(max_chars_per_file, remaining)
            truncated = len(content) > cap
            snippet = content[:cap]
            total_chars += len(snippet)
            results.append(
                {
                    "path": file_path.relative_to(ws).as_posix(),
                    "size_bytes": len(content.encode("utf-8")),
                    "truncated": truncated,
                    "content": snippet,
                }
            )
        return results
