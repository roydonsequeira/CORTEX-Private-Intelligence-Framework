"""Pluggable code-execution sandboxes.

Two backends implement the same ``CodeSandbox`` contract:

- ``restricted`` — the default. RestrictedPython compiled code run in a spawned
  process with a hard timeout and a guarded globals dict. Best-effort, in-process,
  and appropriate for trusted/local use. Given the workspace root, its ``open()``
  can read (never write) workspace files, under the filesystem tool's path rules.
- ``container`` — each snippet runs real CPython in an ephemeral Docker container
  with the network disabled, a read-only root filesystem, all Linux capabilities
  dropped, ``no-new-privileges``, a tmpfs workdir, and CPU/memory/pid limits. The
  OS process boundary is the isolation layer, so this is the backend for untrusted
  or multi-tenant workloads.

Select the backend with ``settings.code_sandbox``. (A capability-free ``wasm``
backend via Pyodide/wasmtime is a planned third option.)
"""

import ast
import base64
import contextlib
import importlib
import io
import json
import math
import multiprocessing
import operator
import types
import warnings
from abc import ABC, abstractmethod
from collections.abc import Callable, Mapping
from datetime import datetime
from pathlib import Path
from typing import Any

import structlog
from pydantic import BaseModel
from RestrictedPython import compile_restricted
from RestrictedPython.Eval import default_guarded_getitem
from RestrictedPython.Guards import (
    guarded_iter_unpack_sequence,
    guarded_unpack_sequence,
    safe_builtins,
)
from RestrictedPython.PrintCollector import PrintCollector

from quietpost.config.settings import Settings
from quietpost.observability.tracing import get_tracer
from quietpost.tools.workspace import (
    check_readable_file,
    ensure_text,
    read_workspace_file,
    resolve_workspace_path,
)

logger = structlog.get_logger(__name__)
_tracer = get_tracer(__name__)


class SandboxResult(BaseModel):
    """Outcome of running a code snippet in a sandbox.

    ``outside`` says that the output or the error can hold text that someone else wrote: the
    code read a workspace file, or was given such a text to use. True unless the backend
    says otherwise.
    """

    success: bool
    output: str
    error: str | None = None
    outside: bool = True


class CodeSandbox(ABC):
    """A backend that runs a Python snippet under some isolation guarantee."""

    # Whether snippets can read workspace files with open(); python_exec tells the
    # model so, and otherwise that there is no file access.
    reads_workspace: bool = False

    @abstractmethod
    async def run(
        self, code: str, timeout_seconds: float, variables: Mapping[str, str] | None = None
    ) -> SandboxResult:
        """Execute code and return its collected stdout or an error.

        ``variables`` are texts that the code can use by name.
        """
        raise NotImplementedError


class RestrictedSandbox(CodeSandbox):
    """Best-effort in-process sandbox using RestrictedPython in a spawned process.

    With ``allowed_root`` set, snippets get a read-only ``open()`` for files in
    that workspace (see ``_workspace_open``); without it there is no file access.
    """

    def __init__(self, allowed_root: str | Path | None = None) -> None:
        self._allowed_root = str(Path(allowed_root).resolve()) if allowed_root is not None else None
        self.reads_workspace = self._allowed_root is not None

    async def run(
        self, code: str, timeout_seconds: float, variables: Mapping[str, str] | None = None
    ) -> SandboxResult:
        """Run RestrictedPython-compiled code in a spawned, time-limited process."""
        import asyncio

        with _tracer.start_as_current_span("sandbox.restricted.run") as span:
            span.set_attribute("sandbox.backend", "restricted")
            return await asyncio.to_thread(
                _run_code_in_subprocess, code, timeout_seconds, self._allowed_root, variables
            )


# The code goes to the container as one argument, and Linux allows 128 KB for one.
_MAX_CONTAINER_CODE = 120_000


class ContainerSandbox(CodeSandbox):
    """OS-isolated sandbox: each snippet runs in a locked-down Docker container."""

    def __init__(
        self,
        image: str = "python:3.12-slim",
        mem_limit: str = "256m",
        pids_limit: int = 128,
        cpus: float = 0.5,
        client: Any | None = None,
    ) -> None:
        self._image = image
        self._mem_limit = mem_limit
        self._pids_limit = pids_limit
        self._cpus = cpus
        self._client = client

    def _get_client(self) -> Any:
        """Return a Docker client, importing the SDK lazily."""
        if self._client is not None:
            return self._client
        try:
            import docker
        except ImportError as exc:  # optional dependency
            raise RuntimeError(
                "code_sandbox='container' requires the docker SDK: "
                "pip install 'quietpost[container]'"
            ) from exc
        self._client = docker.from_env()
        return self._client

    async def run(
        self, code: str, timeout_seconds: float, variables: Mapping[str, str] | None = None
    ) -> SandboxResult:
        """Run code in an ephemeral, network-disabled, read-only container."""
        import asyncio

        given = dict(variables or {})
        with _tracer.start_as_current_span("sandbox.container.run") as span:
            span.set_attribute("sandbox.backend", "container")
            span.set_attribute("sandbox.image", self._image)
            return await asyncio.to_thread(
                self._run_in_container, code, timeout_seconds, given
            )

    def _run_in_container(
        self, code: str, timeout_seconds: float, texts: dict[str, str]
    ) -> SandboxResult:
        """Blocking Docker run with hard resource and capability limits.

        The code can use ``texts`` by name. Someone else wrote them, so what comes back then
        counts as text from outside. They are set before the code runs and aren't put in front
        of it: ``from __future__ import ...`` has to come first in a program.
        """
        outside = bool(texts)
        given = json.dumps({"code": code, "texts": texts}, ensure_ascii=False)
        encoded = base64.b64encode(given.encode("utf-8", "surrogatepass")).decode("ascii")
        if len(encoded) > _MAX_CONTAINER_CODE:
            return SandboxResult(
                success=False,
                output="",
                error="The code and the text it uses are too long for the container sandbox.",
                outside=False,
            )
        client = self._get_client()
        command = [
            "python",
            "-c",
            "import base64, json\n"
            f"given = json.loads(base64.b64decode('{encoded}'))\n"
            "globals().update(given['texts'])\n"
            "exec(compile(given['code'], '<python_exec>', 'exec'))",
        ]
        container = client.containers.run(
            self._image,
            command=command,
            detach=True,
            network_disabled=True,
            read_only=True,
            mem_limit=self._mem_limit,
            pids_limit=self._pids_limit,
            nano_cpus=int(self._cpus * 1_000_000_000),
            cap_drop=["ALL"],
            security_opt=["no-new-privileges:true"],
            tmpfs={"/sandbox": "rw,size=64m,noexec"},
            working_dir="/sandbox",
            user="nobody",
        )
        try:
            try:
                result = container.wait(timeout=timeout_seconds)
            except Exception:  # docker read-timeout on a snippet that ran too long
                with contextlib.suppress(Exception):
                    container.kill()
                return SandboxResult(
                    success=False, output="", error="Execution timed out.", outside=False
                )
            exit_code = int(result.get("StatusCode", 1))
            logs = container.logs(stdout=True, stderr=True).decode("utf-8", "replace")
            if exit_code == 0:
                return SandboxResult(success=True, output=logs.strip(), outside=outside)
            return SandboxResult(
                success=False,
                output="",
                error=logs.strip() or "Code execution failed.",
                outside=outside,
            )
        finally:
            try:
                container.remove(force=True)
            except Exception as exc:
                # Its record holds the code and the texts until someone removes it.
                logger.warning("sandbox_container_left", container=container.id, error=str(exc))


def create_sandbox(settings: Settings) -> CodeSandbox:
    """Return the code sandbox selected by settings.code_sandbox."""
    if settings.code_sandbox == "container":
        return ContainerSandbox(
            image=settings.code_sandbox_image,
            mem_limit=settings.code_sandbox_mem_limit,
            pids_limit=settings.code_sandbox_pids_limit,
            cpus=settings.code_sandbox_cpus,
        )
    return RestrictedSandbox(allowed_root=settings.allowed_root)


# --- RestrictedPython execution primitives (used by RestrictedSandbox) ---------


def _run_code_in_subprocess(
    code: str,
    timeout_seconds: float,
    allowed_root: str | None = None,
    variables: Mapping[str, str] | None = None,
) -> SandboxResult:
    """Run code in a subprocess and terminate it on hard timeout."""
    ctx = multiprocessing.get_context("spawn")
    queue: Any = ctx.Queue()
    process = ctx.Process(
        target=_sandbox_worker, args=(code, queue, allowed_root, dict(variables or {}))
    )
    process.start()
    process.join(timeout_seconds)
    if process.is_alive():
        process.terminate()
        process.join(1)
        problem = "Execution timed out."
    elif queue.empty():
        problem = "Code execution produced no result."
    else:
        success, output, error, outside = queue.get()
        return SandboxResult(success=success, output=output, error=error, outside=outside)
    return SandboxResult(success=False, output="", error=problem, outside=False)


def _sandbox_worker(
    code: str,
    queue: Any,
    allowed_root: str | None = None,
    variables: Mapping[str, str] | None = None,
) -> None:
    """Execute restricted code in an isolated worker process."""
    used: list[str] = []
    try:
        output = _run_code(code, allowed_root, variables, used)
        queue.put((True, output, None, bool(used)))
    except Exception as exc:
        # All errors from untrusted code (including RestrictedPython guard
        # violations, which raise AttributeError) are reported as a failed
        # result rather than crashing the worker with a traceback.
        queue.put((False, "", f"{type(exc).__name__}: {exc}", bool(used)))


_REPL_VALUE_NAME = "quietpost_repl_value"
# (variable name, value) of a trailing ``result = ...`` assignment.
_REPL_ASSIGNED_NAME = "quietpost_repl_assigned"
_NO_OUTPUT_MESSAGE = (
    "(code ran successfully but produced no output — use print() to show results)"
)


def _run_code(
    code: str,
    allowed_root: str | None = None,
    variables: Mapping[str, str] | None = None,
    used: list[str] | None = None,
) -> str:
    """Run RestrictedPython code and return collected output.

    ``variables`` are texts that the code can use by name. ``used`` gets the names of the
    texts that the output can hold: these, once the code starts, and each file it reads.

    A single namespace is used for globals and locals so that a top-level
    function definition is visible when the same snippet calls it (with separate
    dicts, ``def f(): ...`` then ``f()`` raises "name 'f' is not defined").

    Like a REPL, a bare expression on the last line (``fibonacci(20)``) has its
    value reported — LLM-written snippets routinely forget to ``print`` it. A
    snippet that prints nothing and ends in an assignment (``result = 2**100 // 3``)
    reports that variable, so the model never has to guess a value it did not see.
    """
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", SyntaxWarning)
        try:
            byte_code = compile_restricted(_prepare(code), "<quietpost-python-exec>", "exec")
        except SyntaxError as exc:
            # RestrictedPython packs its policy violations into a tuple of lines.
            detail = exc.args[0] if exc.args else exc
            if isinstance(detail, tuple):
                detail = "; ".join(str(item) for item in detail)
            raise SyntaxError(str(detail)) from None
    if used is not None:
        used.extend(variables or {})
    namespace = dict(variables or {}) | _safe_globals(allowed_root, used)
    # One collector for every scope. RestrictedPython gives each function its
    # own by default and only the module's was read, so print() inside a
    # function or method was silently lost ("def main(): print(42)" printed
    # nothing, and the model was told to use print()).
    printed = PrintCollector(_guarded_getattr)  # type: ignore[no-untyped-call]
    namespace["_print_"] = lambda _getattr_=None: printed
    stdout = io.StringIO()
    with contextlib.redirect_stdout(stdout):
        exec(byte_code, namespace)  # noqa: S102
    collected = printed()
    direct_stdout = stdout.getvalue()
    parts = [part for part in (direct_stdout, collected) if part]
    value = namespace.get(_REPL_VALUE_NAME)
    if value is not None:
        parts.append(value if isinstance(value, str) else repr(value))
    assigned = namespace.get(_REPL_ASSIGNED_NAME)
    if not parts and isinstance(assigned, tuple) and assigned[1] is not None:
        parts.append(f"{assigned[0]} = {assigned[1]!r}")
    output ="\n".join(parts).strip()
    return output or _NO_OUTPUT_MESSAGE


def _prepare(code: str) -> str | ast.Module:
    """Parse the snippet once and apply the rewrites below before compiling.

    Code that does not parse is returned unchanged so RestrictedPython reports
    the error.
    """
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return code
    rewritten: ast.Module = _MainGuard().visit(_ItemAugAssign().visit(tree))
    _capture_last_expression(rewritten)
    ast.fix_missing_locations(rewritten)
    return rewritten


class _ItemAugAssign(ast.NodeTransformer):
    """Rewrite ``d[k] += v`` and ``obj.attr += v`` as a read, an update and a write.

    RestrictedPython refuses augmented assignment to items and attributes at
    compile time, so the everyday counting idiom ``counts[word] += 1`` failed,
    and the model then stated a result it never computed (live case C18). As in
    Python, the container and key are evaluated once; the rewritten read and
    write go through the same guards as any other item or attribute access.
    Slices (``xs[1:3] += ...``) are left for RestrictedPython to refuse.
    """

    def __init__(self) -> None:
        self._count = 0

    def _temp(self) -> str:
        self._count += 1
        return f"quietpost_aug_{self._count}"

    def visit_AugAssign(self, node: ast.AugAssign) -> ast.AST | list[ast.stmt]:
        target = node.target
        if isinstance(target, ast.Subscript) and not isinstance(target.slice, ast.Slice):
            holder, key, current = self._temp(), self._temp(), self._temp()
            statements: list[ast.stmt] = [
                _bind(holder, target.value),
                _bind(key, target.slice),
                _bind(current, ast.Subscript(value=_name(holder), slice=_name(key), ctx=ast.Load())),
                ast.AugAssign(target=_name(current, ast.Store()), op=node.op, value=node.value),
                ast.Assign(
                    targets=[ast.Subscript(value=_name(holder), slice=_name(key), ctx=ast.Store())],
                    value=_name(current),
                ),
            ]
        elif isinstance(target, ast.Attribute):
            holder, current = self._temp(), self._temp()
            statements = [
                _bind(holder, target.value),
                _bind(current, ast.Attribute(value=_name(holder), attr=target.attr, ctx=ast.Load())),
                ast.AugAssign(target=_name(current, ast.Store()), op=node.op, value=node.value),
                ast.Assign(
                    targets=[ast.Attribute(value=_name(holder), attr=target.attr, ctx=ast.Store())],
                    value=_name(current),
                ),
            ]
        else:
            return node
        return [ast.copy_location(statement, node) for statement in statements]


class _MainGuard(ast.NodeTransformer):
    """Run the body of ``if __name__ == "__main__":`` unconditionally.

    Complete programs a model writes usually end with this guard, and
    RestrictedPython rejects the name ``__name__``, so "run it" on such a
    program was a compile error. The snippet is the main program, so the guard
    is true; replacing it with its body removes the only reference to
    ``__name__`` and grants nothing else.
    """

    def visit_If(self, node: ast.If) -> ast.AST | list[ast.stmt]:
        self.generic_visit(node)
        return node.body if _is_main_guard(node.test) else node


def _is_main_guard(test: ast.expr) -> bool:
    """True for ``__name__ == "__main__"`` written either way round."""
    if not (
        isinstance(test, ast.Compare)
        and len(test.ops) == 1
        and isinstance(test.ops[0], ast.Eq)
        and len(test.comparators) == 1
    ):
        return False
    sides = (test.left, test.comparators[0])
    names = [side.id for side in sides if isinstance(side, ast.Name)]
    constants = [side.value for side in sides if isinstance(side, ast.Constant)]
    return names == ["__name__"] and constants == ["__main__"]


def _name(identifier: str, ctx: ast.expr_context | None = None) -> ast.Name:
    return ast.Name(id=identifier, ctx=ctx or ast.Load())


def _bind(identifier: str, value: ast.expr) -> ast.Assign:
    return ast.Assign(targets=[_name(identifier, ast.Store())], value=value)


def _capture_last_expression(tree: ast.Module) -> None:
    """Rewrite a trailing bare expression into an assignment the runner can read.

    ``print(...)`` calls are left alone (their value is always None).
    """
    if tree.body and isinstance(tree.body[-1], ast.Assign | ast.AugAssign):
        target = _single_name_target(tree.body[-1])
        if target is None:
            return
        capture = ast.parse(f"{_REPL_ASSIGNED_NAME} = ({target!r}, {target})").body[0]
        tree.body.append(ast.copy_location(capture, tree.body[-1]))
        return
    if not tree.body or not isinstance(tree.body[-1], ast.Expr):
        return
    last = tree.body[-1]
    if (
        isinstance(last.value, ast.Call)
        and isinstance(last.value.func, ast.Name)
        and last.value.func.id == "print"
    ):
        return
    tree.body[-1] = ast.copy_location(
        ast.Assign(
            targets=[ast.Name(id=_REPL_VALUE_NAME, ctx=ast.Store())],
            value=last.value,
        ),
        last,
    )


def _single_name_target(statement: ast.stmt) -> str | None:
    """The variable name a simple assignment binds (``x = ...``, ``x += ...``), else None."""
    if isinstance(statement, ast.Assign):
        targets = statement.targets
        if len(targets) == 1 and isinstance(targets[0], ast.Name):
            return targets[0].id
        return None
    target = statement.target if isinstance(statement, ast.AugAssign) else None
    return target.id if isinstance(target, ast.Name) else None


# Pure-computation stdlib modules the sandbox permits `import` for. None of these
# expose the filesystem, network, subprocess, or interpreter internals, and the
# attribute guard still blocks any traversal from them into other modules — so
# `import os` stays blocked and the json -> codecs -> sys -> os escape still fails.
_SAFE_MODULES = frozenset(
    {
        "math", "cmath", "statistics", "random", "decimal", "fractions",
        "json", "csv", "datetime", "itertools", "functools", "operator", "re",
        "string", "textwrap", "collections", "heapq", "bisect", "calendar",
        "uuid", "hashlib", "base64", "unicodedata", "typing", "enum", "dataclasses",
        "time",
        # Imported lazily from C by datetime.strptime/time.strptime; that import
        # runs through the sandbox's __import__, so it must be allowed explicitly.
        "_strptime",
    }
)


def _safe_import(
    name: str,
    _globals: Any = None,
    _locals: Any = None,
    fromlist: tuple[str, ...] = (),
    level: int = 0,
) -> Any:
    """A restricted ``__import__`` allowing only a whitelist of safe stdlib modules.

    LLM-generated code routinely writes ``import math`` / ``import json``; without
    this, every such snippet fails with "__import__ not found". Only pure-
    computation modules in ``_SAFE_MODULES`` are permitted; anything else (os, sys,
    subprocess, socket, …) raises ImportError.
    """
    if level != 0:
        raise ImportError("relative imports are not permitted in the sandbox")
    root = name.split(".")[0]
    if root not in _SAFE_MODULES:
        raise ImportError(f"import of '{name}' is not permitted in the sandbox")
    module = importlib.import_module(name)
    # Match __import__ semantics: bare `import a.b` binds the top package `a`.
    return module if fromlist else importlib.import_module(root)


def _guarded_getattr(obj: object, name: str, default: Any = None) -> Any:
    """Attribute guard: block dunders and any access that yields a module object.

    Returning module objects is the primary sandbox-escape vector: from a single
    whitelisted module (e.g. ``json``) an attacker can otherwise reach ``codecs``,
    then ``sys``, then ``sys.modules['os']``. Blocking underscore-prefixed names
    and module returns closes that traversal.
    """
    if name.startswith("_"):
        raise AttributeError(f"access to '{name}' is not permitted in the sandbox")
    value = getattr(obj, name, default)
    if isinstance(value, types.ModuleType):
        raise AttributeError(f"access to module '{name}' is not permitted in the sandbox")
    return value


def _guarded_hasattr(obj: object, name: str) -> bool:
    """``hasattr`` routed through the same guard as attribute reads."""
    try:
        _guarded_getattr(obj, name)
    except AttributeError:
        return False
    return hasattr(obj, name)


def _guarded_write(obj: Any) -> Any:
    """Write guard for ``obj.attr = v`` / ``obj[k] = v``.

    Each snippet runs in its own short-lived process, so mutating ordinary
    objects (lists, dicts, instances of snippet-defined classes) cannot affect
    Quietpost. Writes onto modules are still refused, and underscore attributes are
    already rejected at compile time by RestrictedPython.
    """
    if isinstance(obj, types.ModuleType):
        raise TypeError("modifying modules is not permitted in the sandbox")
    return obj


_INPLACE_OPS: dict[str, Any] = {
    "+=": operator.iadd,
    "-=": operator.isub,
    "*=": operator.imul,
    "/=": operator.itruediv,
    "//=": operator.ifloordiv,
    "%=": operator.imod,
    "**=": operator.ipow,
    "@=": operator.imatmul,
    "<<=": operator.ilshift,
    ">>=": operator.irshift,
    "&=": operator.iand,
    "|=": operator.ior,
    "^=": operator.ixor,
}


def _inplace_var(op: str, target: Any, value: Any) -> Any:
    """Implement augmented assignment (``total += i``) for RestrictedPython."""
    try:
        return _INPLACE_OPS[op](target, value)
    except KeyError:
        raise SyntaxError(f"unsupported augmented assignment operator {op!r}") from None


_READ_MODES = frozenset({"r", "rt", "tr", "rb", "br"})


def _workspace_open(
    root: Path, opened: list[str] | None = None
) -> Callable[..., io.StringIO | io.BytesIO]:
    """Build the sandbox's ``open()``: read-only and confined to the workspace ``root``.

    Seen live: asked to "read README.md, then use Python to count" a word, the
    model wrote ``with open('README.md') as f``; with no ``open`` the code failed
    and the model stated a count it never computed. This opener follows the
    filesystem tool's path rules (no "..", no absolute paths, symlinks resolved
    inside the root, 1 MB, text only) and also refuses hidden paths such as
    .env, .git and .quietpost. The file is read here, by trusted code, and handed to
    the snippet as an in-memory copy, so the snippet never holds a real file handle.
    Extra arguments (encoding, newline, ...) are accepted and ignored. Each file it
    hands over is noted in ``opened``.
    """

    def sandbox_open(
        file: object, mode: str = "r", *args: object, **kwargs: object
    ) -> io.StringIO | io.BytesIO:
        if not isinstance(file, str):
            raise TypeError("open() takes a path relative to the Quietpost workspace")
        if mode not in _READ_MODES:
            raise PermissionError(
                "open() in the sandbox is read-only; to save a file, use the filesystem tool"
            )
        path = resolve_workspace_path(root, file)
        relative = path.relative_to(root)
        display = relative.as_posix()
        if any(part.startswith(".") for part in relative.parts):
            raise PermissionError(f"hidden files cannot be opened in the sandbox: {display}")
        check_readable_file(path, display)
        raw = read_workspace_file(root, path, display)
        ensure_text(raw, display)
        if opened is not None:
            opened.append(display)
        if "b" in mode:
            return io.BytesIO(raw)
        # Text mode translates line endings, as open() does.
        text = raw.decode("utf-8", errors="replace")
        return io.StringIO(text.replace("\r\n", "\n").replace("\r", "\n"))

    return sandbox_open


def _safe_globals(
    allowed_root: str | None = None, opened: list[str] | None = None
) -> dict[str, Any]:
    """Return the restricted globals dict used for all code execution.

    ``open`` exists only when a workspace root is given, and only for reading.
    """
    builtins = dict(safe_builtins)
    if allowed_root is not None:
        builtins["open"] = _workspace_open(Path(allowed_root).resolve(), opened)
    builtins.update(
        {
            "__import__": _safe_import,
            "__metaclass__": type,
            "getattr": _guarded_getattr,
            "hasattr": _guarded_hasattr,
            "isinstance": isinstance,
            "issubclass": issubclass,
            "type": type,
            "object": object,
            "super": super,
            "property": property,
            "staticmethod": staticmethod,
            "classmethod": classmethod,
            "iter": iter,
            "next": next,
            "frozenset": frozenset,
            "format": format,
            "bin": bin,
            "hex": hex,
            "oct": oct,
            "ord": ord,
            "chr": chr,
            "repr": repr,
            "hash": hash,
            "callable": callable,
            "slice": slice,
            "complex": complex,
            "bytes": bytes,
            "len": len,
            "range": range,
            "enumerate": enumerate,
            "str": str,
            "int": int,
            "float": float,
            "list": list,
            "dict": dict,
            "set": set,
            "tuple": tuple,
            "bool": bool,
            "abs": abs,
            "min": min,
            "max": max,
            "sum": sum,
            "round": round,
            "sorted": sorted,
            "reversed": reversed,
            "zip": zip,
            "map": map,
            "filter": filter,
            "all": all,
            "any": any,
            "divmod": divmod,
            "pow": pow,
        }
    )
    return {
        "__builtins__": builtins,
        "__metaclass__": type,
        "__name__": "quietpost_sandbox",
        "_print_": PrintCollector,
        "_write_": _guarded_write,
        "_inplacevar_": _inplace_var,
        "_getattr_": _guarded_getattr,
        "_getitem_": default_guarded_getitem,
        "_getiter_": iter,
        "_iter_unpack_sequence_": guarded_iter_unpack_sequence,
        "_unpack_sequence_": guarded_unpack_sequence,
        "json": json,
        "math": math,
        "datetime": datetime,
    }
