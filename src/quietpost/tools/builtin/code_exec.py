"""Python execution tool — delegates to a pluggable CodeSandbox backend."""

import ast
import time
from typing import cast

from quietpost.config.settings import Settings
from quietpost.tools.base import BaseTool, ToolResult, ToolSchema
from quietpost.tools.sandbox import CodeSandbox, RestrictedSandbox, create_sandbox

_MAX_OUTPUT_CHARS = 8192
_PARAMETERS = {
    "type": "object",
    "properties": {"code": {"type": "string"}},
    "required": ["code"],
    "additionalProperties": False,
}
_READS_WORKSPACE_DESCRIPTION = (
    "Execute Python code in a sandboxed environment. Code can read workspace files with "
    "open() but not write them; no network, no subprocess. Use for computation, data "
    "transformation, and analysis."
)


class CodeExecutionTool(BaseTool):
    """Execute Python code in a sandbox chosen by configuration.

    The backend is pluggable (see quietpost.tools.sandbox): the default
    ``restricted`` backend compiles with RestrictedPython and runs in a spawned,
    time-limited process with a guarded globals dict — best-effort, in-process,
    for trusted/local use. The ``container`` backend runs each snippet in an
    ephemeral, network-disabled, read-only Docker container with dropped
    capabilities and CPU/memory/pid limits, giving OS-level isolation for
    untrusted workloads.
    """

    schema = ToolSchema(
        name="python_exec",
        description=(
            "Execute Python code in a sandboxed environment. No file access, no network, "
            "no subprocess. Use for computation, data transformation, and analysis."
        ),
        parameters=_PARAMETERS,
    )

    def __init__(
        self, timeout_seconds: float = 10.0, sandbox: CodeSandbox | None = None
    ) -> None:
        self._timeout_seconds = timeout_seconds
        self._sandbox = sandbox or RestrictedSandbox()

    @classmethod
    def from_settings(cls, settings: Settings) -> "CodeExecutionTool":
        """Create a CodeExecutionTool with the sandbox backend from Quietpost settings."""
        sandbox = create_sandbox(settings)
        tool = WorkspaceCodeExecutionTool if sandbox.reads_workspace else cls
        # The registry ends a call that takes too long, but not the program that it started.
        limit = min(settings.code_exec_timeout_seconds, settings.tool_timeout_seconds)
        return tool(limit, sandbox=sandbox)

    async def execute(self, **kwargs: object) -> ToolResult:
        """Run the submitted code in the configured sandbox backend.

        ``variables`` are texts that the code can use by name. They come from the agent
        (see ToolRegistry.execute): the schema has no such argument, so a model can't
        pass any. What the code prints then counts as text from outside, as it does when
        the code read a file.
        """
        start = time.monotonic()
        code = _repair_escaped_newlines(str(kwargs["code"]))
        variables = cast(dict[str, str], kwargs.get("variables") or {})
        result = await self._sandbox.run(code, self._timeout_seconds, variables)
        return ToolResult(
            tool_name=self.schema.name,
            success=result.success,
            output=_truncate(result.output) if result.success else "",
            error=None if result.success else result.error or "Code execution failed.",
            execution_time_ms=(time.monotonic() - start) * 1000,
            outside=result.outside,
        )


class WorkspaceCodeExecutionTool(CodeExecutionTool):
    """python_exec on a sandbox whose open() reads workspace files.

    The description says so: told "no file access", a model that needs a file's
    contents guesses the answer instead of reading the file.
    """

    schema = ToolSchema(
        name="python_exec", description=_READS_WORKSPACE_DESCRIPTION, parameters=_PARAMETERS
    )


def _repair_escaped_newlines(code: str) -> str:
    """Undo double escaping that small models put in tool-call JSON.

    Seen: code sent with a literal backslash-n instead of each line break, and
    with escaped quotes (name = \\"Roydon\\"), both SyntaxErrors. Code that
    already parses is never changed, so escapes inside string literals
    (print("a\\nb")) are safe; a repair is used only if the result parses.
    """
    if "\\" not in code:
        return code
    try:
        ast.parse(code)
        return code
    except SyntaxError:
        pass
    newlines = code.replace("\\r\\n", "\n").replace("\\n", "\n").replace("\\t", "\t")
    quotes = newlines.replace('\\"', '"').replace("\\'", "'")
    for repaired in (newlines, quotes):
        try:
            ast.parse(repaired)
        except SyntaxError:
            continue
        return repaired
    return code


def _truncate(output: str) -> str:
    """Truncate sandbox output to the configured hard limit."""
    if len(output) <= _MAX_OUTPUT_CHARS:
        return output
    return output[:_MAX_OUTPUT_CHARS] + "\n[output truncated]"
