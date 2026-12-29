"""Pluggable code-execution sandboxes.

Two backends implement the same ``CodeSandbox`` contract:

- ``restricted`` — the default. RestrictedPython compiled code run in a process of its
  own with a hard timeout. The process starts with the few environment variables that
  Python needs and one module of Quietpost's, ``sandbox_worker.py``, which gives up files,
  the network and other processes before the code runs. Best effort, for trusted/local
  use: nothing outside of Python holds it on Windows. Given the workspace root, its
  ``open()`` can read (never write) workspace files: the server reads them for it, under
  the filesystem tool's path rules.
- ``container`` — each snippet runs real CPython in an ephemeral Docker container
  with the network disabled, a read-only root filesystem, all Linux capabilities
  dropped, ``no-new-privileges``, a tmpfs workdir, and CPU/memory/pid limits. The
  OS process boundary is the isolation layer, so this is the backend for untrusted
  or multi-tenant workloads.

Select the backend with ``settings.code_sandbox``. (A capability-free ``wasm``
backend via Pyodide/wasmtime is a planned third option.)
"""

import base64
import contextlib
import json
import os
import subprocess
import sys
import threading
import time
from abc import ABC, abstractmethod
from collections.abc import Mapping
from concurrent.futures import Future
from pathlib import Path
from typing import Any

import RestrictedPython
import structlog
from pydantic import BaseModel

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
    """Best-effort sandbox using RestrictedPython in a bare process of its own.

    With ``allowed_root`` set, snippets get a read-only ``open()`` for files in
    that workspace (see ``_read_for_code``); without it there is no file access.
    """

    def __init__(self, allowed_root: str | Path | None = None) -> None:
        self._allowed_root = Path(allowed_root).resolve() if allowed_root is not None else None
        self.reads_workspace = self._allowed_root is not None

    async def run(
        self, code: str, timeout_seconds: float, variables: Mapping[str, str] | None = None
    ) -> SandboxResult:
        """Run RestrictedPython-compiled code in a bare, time-limited process."""
        import asyncio

        with _tracer.start_as_current_span("sandbox.restricted.run") as span:
            span.set_attribute("sandbox.backend", "restricted")
            return await asyncio.to_thread(
                _run_in_worker, code, timeout_seconds, self._allowed_root, variables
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


# --- The process of the restricted sandbox --------------------------------------

_START = (
    "import sys; sys.path += sys.argv[1:]; import sandbox_worker; "
    "del sys.path[-2:]; sandbox_worker.main()"
)
# What Python itself needs to start and to know the time zone. The rest of the environment
# can hold keys and passwords.
_VARIABLES = ("TZ", "SYSTEMROOT", "PATH") if sys.platform == "win32" else ("TZ", "LD_LIBRARY_PATH")
_MAX_MESSAGE_BYTES = 4_000_000
# How many reads of workspace files may be under way at once, for all programs together.
_READS = threading.BoundedSemaphore(8)

# What the server sends a program that wants to read a file, and whether it holds the file.
_Reply = tuple[dict[str, str], bool]


def _run_in_worker(
    code: str,
    timeout_seconds: float,
    root: Path | None = None,
    texts: Mapping[str, str] | None = None,
    start: str = _START,
) -> SandboxResult:
    """Run code in a process of its own, which is ended when the time is up.

    If the code asks for an encoding that isn't loaded, it is run once more with all of them,
    in what is left of the time (see ``sandbox_worker._ask_for_encodings``).
    """
    outside = late = False
    answer: dict[str, Any] = {}
    deadline = time.monotonic() + timeout_seconds
    given = {"code": code, "texts": dict(texts or {}), "files": root is not None}
    for every_encoding in (False, True):
        try:
            process = _start_worker(start)
        except OSError as exc:
            return SandboxResult(
                success=False, output="", error=f"Python could not be started: {exc}", outside=False
            )
        message = given | {"encodings": every_encoding}
        answer, had_text, late = _converse(process, message, deadline, root)
        outside = outside or had_text
        if "encodings" not in answer:
            break
    output, error = answer.get("output"), answer.get("error")
    if isinstance(output, str):
        return SandboxResult(success=True, output=output, outside=outside)
    if isinstance(error, str):
        return SandboxResult(success=False, output="", error=error, outside=outside)
    late = late or time.monotonic() >= deadline
    problem = "Execution timed out." if late else "Code execution produced no result."
    return SandboxResult(success=False, output="", error=problem, outside=False)


def _converse(
    process: "subprocess.Popen[bytes]", given: dict[str, Any], deadline: float, root: Path | None
) -> tuple[dict[str, Any], bool, bool]:
    """Give the process a program and the files it asks for, and return its last message.

    Two facts that the server keeps itself come with it: whether the program was given text
    from outside, and whether the disk didn't answer in time. Lines of JSON go both ways (see
    ``sandbox_worker.main``). Whatever runs in that process may answer with any bytes it likes,
    so they are only ever read as JSON.
    """
    outside = False
    left = max(0.0, deadline - time.monotonic())
    clock = threading.Timer(left, process.kill)
    clock.start()
    try:
        _send(process, given | {"seconds": left + 5})
        while True:
            answer = _receive(process)
            if "started" in answer:
                outside = outside or bool(given["texts"])
            elif "read" in answer and root is not None:
                reply, handed_over = _answer_read_by(deadline, root, answer["read"])
                outside = outside or handed_over
                _send(process, reply)
            else:
                return answer, outside, False
    except TimeoutError:
        return {}, outside, True
    except (OSError, ValueError, RecursionError):  # it ended, or what it said makes no sense
        return {}, outside, False
    finally:
        clock.cancel()
        process.kill()
        process.wait()
        for pipe in (process.stdin, process.stdout):
            with contextlib.suppress(OSError):  # a last message that nobody read
                if pipe is not None:
                    pipe.close()


def _start_worker(start: str) -> "subprocess.Popen[bytes]":
    """Start a Python that has nothing but the standard library and RestrictedPython."""
    python = sys.executable
    options: dict[str, Any] = {}
    if sys.platform == "win32":
        # In a virtual environment, python.exe only starts the real one.
        python = getattr(sys, "_base_executable", None) or python
        options["creationflags"] = subprocess.CREATE_NO_WINDOW
    else:
        options["start_new_session"] = True
    process: subprocess.Popen[bytes] = subprocess.Popen(
        [python, "-I", "-S", "-X", "utf8", "-c", start, *map(str, _library_folders())],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        env={name: os.environ[name] for name in _VARIABLES if name in os.environ},
        **options,
    )
    return process


def _library_folders() -> tuple[Path, Path]:
    """Where that Python finds ``sandbox_worker`` and RestrictedPython, last on its path."""
    return Path(__file__).parent, Path(RestrictedPython.__file__).parent.parent


def _send(process: "subprocess.Popen[bytes]", message: dict[str, Any]) -> None:
    assert process.stdin is not None
    process.stdin.write(json.dumps(message).encode("ascii") + b"\n")
    process.stdin.flush()


def _receive(process: "subprocess.Popen[bytes]") -> dict[str, Any]:
    assert process.stdout is not None
    message = json.loads(process.stdout.readline(_MAX_MESSAGE_BYTES))
    if not isinstance(message, dict):
        raise ValueError("not a message")
    return message


def _answer_read_by(deadline: float, root: Path, name: object) -> _Reply:
    """``_answer_read``, or TimeoutError if the disk doesn't answer in time.

    A network drive, or a file that a sync service has to fetch first, can hold a read for
    minutes, and nothing in Python can end the thread that waits for it. So the read gets a
    thread of its own, which is left behind, and ``_READS`` limits how many can be.
    """
    if not _READS.acquire(timeout=max(0.0, deadline - time.monotonic())):
        raise TimeoutError
    reply: Future[_Reply] = Future()

    def read() -> None:
        try:
            reply.set_result(_answer_read(root, name))
        except BaseException as exc:
            reply.set_exception(exc)
        finally:
            _READS.release()

    try:
        threading.Thread(target=read, name="sandbox-read", daemon=True).start()
    except RuntimeError:  # the system has no thread to give
        _READS.release()
        raise
    return reply.result(timeout=max(0.0, deadline - time.monotonic()))


def _answer_read(root: Path, name: object) -> _Reply:
    """The answer to code that wants to read a file, and whether it holds the file."""
    try:
        if not isinstance(name, str):
            raise TypeError("open() takes a path relative to the Quietpost workspace")
        raw = _read_for_code(root, name)
    except (OSError, TypeError, ValueError) as exc:
        # The program gets an error of the same kind, made from the message alone. That is too
        # little for a UnicodeEncodeError, which a name that Linux can't write ends in.
        kind = UnicodeError if isinstance(exc, UnicodeError) else type(exc)
        return {"error": kind.__name__, "message": str(exc)}, False
    return {"data": base64.b64encode(raw).decode("ascii")}, True


def _read_for_code(root: Path, name: str) -> bytes:
    """Read a file of the workspace ``root`` for code in the sandbox.

    This follows the filesystem tool's path rules (no "..", no absolute paths, symlinks
    resolved inside the root, 1 MB, text only) and also refuses hidden paths such as .env,
    .git and .quietpost.
    """
    path = resolve_workspace_path(root, name)
    relative = path.relative_to(root)
    display = relative.as_posix()
    if any(part.startswith(".") for part in relative.parts):
        raise PermissionError(f"hidden files cannot be opened in the sandbox: {display}")
    check_readable_file(path, display)
    raw = read_workspace_file(root, path, display)
    ensure_text(raw, display)
    return raw
