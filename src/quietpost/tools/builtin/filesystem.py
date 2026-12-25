"""Filesystem tool — safe read/write/list/exists under an allowed root."""

import json
import time
from functools import partial
from pathlib import Path

import anyio

from quietpost.config.settings import Settings
from quietpost.tools.base import BaseTool, ToolResult, ToolSchema
from quietpost.tools.workspace import (
    check_readable_file,
    ensure_not_hidden,
    ensure_text,
    read_workspace_file,
    resolve_workspace_path,
    write_workspace_file,
)

_MAX_WRITE_BYTES = 524_288


def infer_action(kwargs: dict[str, object]) -> str:
    """The requested action, inferred when the model left it out.

    Seen: {"path": "notes.txt", "content": "x"} and {"path": "C:/.../hosts"} with
    no action, which failed validation and left the model asking the user which
    action to use. Content means a write; a directory-like path means a listing.
    """
    if kwargs.get("action"):
        return str(kwargs["action"])
    if "content" in kwargs:
        return "write_file"
    path = str(kwargs.get("path", "")).strip()
    if path in ("", ".", "./", "/") or path.endswith(("/", "\\")):
        return "list_directory"
    return "read_file"


class FileSystemTool(BaseTool):
    """Read, write, and list files under a constrained workspace root."""

    schema = ToolSchema(
        name="filesystem",
        description=(
            "Read, write, and list files in the Quietpost workspace. Paths are relative "
            "to the workspace root. Writing never replaces an existing file unless "
            "overwrite is true, which requires the user to have explicitly asked for it."
        ),
        parameters={
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["read_file", "write_file", "list_directory", "file_exists"],
                },
                "path": {"type": "string"},
                "content": {"type": "string"},
                "overwrite": {"type": "boolean"},
            },
            # Models often omit `action`; it is inferred (see infer_action).
            "required": ["path"],
            "additionalProperties": False,
        },
    )

    def __init__(
        self,
        allowed_root: str | Path = ".",
        allowed_extensions: list[str] | None = None,
        protected_dirs: list[str | Path] | None = None,
    ) -> None:
        self._allowed_root = Path(allowed_root).resolve()
        self._allowed_extensions = set(
            allowed_extensions or [".txt", ".md", ".json", ".csv", ".py"]
        )
        self._protected_dirs = [Path(p).resolve() for p in protected_dirs or []]

    @classmethod
    def from_settings(cls, settings: Settings) -> "FileSystemTool":
        """Create a FileSystemTool from Quietpost settings.

        Quietpost's own package and the plugins folder are write-protected even when
        the workspace root is widened to contain them: a .py file written there
        would run, unsandboxed, the next time Quietpost starts.
        """
        protected: list[str | Path] = [Path(__file__).resolve().parents[2]]
        if settings.plugins_dir is not None:
            protected.append(settings.plugins_dir)
        return cls(
            settings.allowed_root,
            settings.allowed_write_extensions,
            protected_dirs=protected,
        )

    async def execute(self, **kwargs: object) -> ToolResult:
        """Execute a filesystem action with path validation at point of use."""
        start = time.monotonic()
        action = infer_action(kwargs)
        try:
            path = self._resolve_path(str(kwargs["path"]))
            ensure_not_hidden(self._allowed_root, path)
            if action == "read_file":
                output = await self._read_file(path)
            elif action == "write_file":
                output = await self._write_file(
                    path, str(kwargs.get("content", "")), overwrite=kwargs.get("overwrite") is True
                )
            elif action == "list_directory":
                output = await self._list_directory(path)
            elif action == "file_exists":
                output = json.dumps(path.exists())
            else:
                output = f"Unsupported action: {action}"
                return _result(False, output, time.monotonic() - start)
            # A listing has the names of files, not their text.
            elapsed = time.monotonic() - start
            return _result(True, output, elapsed, outside=action == "read_file")
        except (OSError, ValueError) as exc:
            # ValueError covers UnicodeDecodeError on binary files.
            return _result(False, "", time.monotonic() - start, str(exc))

    def _resolve_path(self, raw_path: str) -> Path:
        """Resolve and validate a path under the allowed root (see resolve_workspace_path)."""
        return resolve_workspace_path(self._allowed_root, raw_path)

    async def _read_file(self, path: Path) -> str:
        """Read a UTF-8 text file up to the maximum allowed size."""
        display = self._display(path)
        check_readable_file(path, display)
        raw = await anyio.to_thread.run_sync(read_workspace_file, self._allowed_root, path, display)
        ensure_text(raw, display)
        return raw.decode("utf-8", errors="replace")

    async def _write_file(self, path: Path, content: str, overwrite: bool = False) -> str:
        """Write UTF-8 content to an allowed extension under the allowed root.

        Existing files are never replaced unless ``overwrite`` is set, hidden paths
        are refused for every action (see execute), and Quietpost's own code and
        plugins folder are never written. This keeps a manipulated or confused
        model from clobbering the workspace — a "delete everything" prompt cannot
        turn into "overwrite everything".
        """
        relative = path.relative_to(self._allowed_root)
        if any(path.is_relative_to(protected) for protected in self._protected_dirs):
            raise OSError(
                f"Access denied: {relative} is inside Quietpost's own code or plugins "
                "folder, which the agent cannot modify."
            )
        exists = OSError(
            f"{relative} already exists. It was not changed. Only set overwrite=true "
            "if the user explicitly asked to replace this file."
        )
        if path.exists() and not overwrite:
            raise exists
        if path.suffix not in self._allowed_extensions:
            allowed = ", ".join(sorted(self._allowed_extensions))
            raise OSError(f"Extension '{path.suffix}' is not allowed for writes (allowed: {allowed}).")
        data = content.encode("utf-8")
        if len(data) > _MAX_WRITE_BYTES:
            raise OSError("Content exceeds 512KB write limit.")
        write = partial(
            write_workspace_file,
            self._allowed_root,
            path,
            data,
            overwrite=overwrite,
            display=self._display(path),
        )
        try:
            await anyio.to_thread.run_sync(write)
        except FileExistsError:
            # Created by someone else after the check above.
            raise exists from None
        return f"Wrote {len(content)} characters to {self._display(path)}"

    async def _list_directory(self, path: Path) -> str:
        """List entries in a directory (directories are suffixed with '/')."""
        if not path.is_dir():
            raise OSError(f"Not a directory: {self._display(path)}")
        entries = sorted(
            (p.name + "/" if p.is_dir() else p.name)
            for p in path.iterdir()
            if not p.name.startswith(".")
        )
        return json.dumps(entries)

    def _display(self, path: Path) -> str:
        """Render a path relative to the workspace root for messages."""
        try:
            return str(path.relative_to(self._allowed_root)) or "."
        except ValueError:
            return path.name


def _result(
    success: bool,
    output: str,
    elapsed_seconds: float,
    error: str | None = None,
    outside: bool = False,
) -> ToolResult:
    """Build a ToolResult for filesystem operations."""
    return ToolResult(
        tool_name="filesystem",
        success=success,
        output=output,
        error=error,
        execution_time_ms=elapsed_seconds * 1000,
        outside=outside,
    )
