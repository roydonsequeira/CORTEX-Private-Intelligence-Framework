"""Unit tests for the pluggable code sandboxes."""

import ast
import asyncio
import contextlib
import encodings
import functools
import io
import pkgutil
import re
import subprocess
import sys
from encodings.aliases import aliases
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest
import structlog

from quietpost.config.settings import Settings
from quietpost.tools.sandbox import (
    ContainerSandbox,
    RestrictedSandbox,
    _read_for_code,
    create_sandbox,
)
from quietpost.tools.sandbox_worker import MAX_OUTPUT_CHARS, SAFE_MODULES, run_code
from quietpost.tools.workspace import MAX_PATH_CHARS, resolve_workspace_path


def _run_code(code: str, root: Path | None = None) -> str:
    """Run code in this process, which is quicker than in the sandbox's own."""
    return run_code(code, read=functools.partial(_read_for_code, root) if root else None)


@pytest.mark.asyncio
async def test_restricted_sandbox_runs_and_blocks_escape() -> None:
    """The restricted backend computes and still blocks the module-traversal escape."""
    ok = await RestrictedSandbox().run("print(6 * 7)", timeout_seconds=5.0)
    assert ok.success is True
    assert "42" in ok.output

    escape = await RestrictedSandbox().run(
        "os = json.codecs.sys.modules.get('os')\nprint(os.getcwd())", timeout_seconds=5.0
    )
    assert escape.success is False
    assert "getcwd" not in escape.output


@pytest.mark.asyncio
async def test_restricted_sandbox_defines_and_calls_function() -> None:
    """A snippet may define a function and call it (single-namespace exec)."""
    code = "def f():\n    return 42\nprint(f())"
    result = await RestrictedSandbox().run(code, timeout_seconds=5.0)
    assert result.success is True
    assert "42" in result.output


@pytest.mark.asyncio
async def test_restricted_sandbox_supports_tuple_unpacking() -> None:
    """Tuple-unpacking assignment works (needs the _unpack_sequence_ guard)."""
    result = await RestrictedSandbox().run("a, b = 1, 2\nprint(a + b)", timeout_seconds=5.0)
    assert result.success is True
    assert "3" in result.output


@pytest.mark.asyncio
async def test_restricted_sandbox_runs_iterative_fibonacci() -> None:
    """The canonical demo snippet (unpacking + loop + function) runs correctly."""
    code = (
        "def fibonacci(n):\n"
        "    a, b = 0, 1\n"
        "    for _ in range(n - 1):\n"
        "        a, b = b, a + b\n"
        "    return a\n"
        "print(fibonacci(20))"
    )
    result = await RestrictedSandbox().run(code, timeout_seconds=5.0)
    assert result.success is True
    assert "4181" in result.output


@pytest.mark.asyncio
async def test_restricted_sandbox_allows_safe_imports() -> None:
    """Common pure-computation modules can be imported (LLMs write `import math`)."""
    result = await RestrictedSandbox().run(
        "import math\nprint(math.comb(20, 2))", timeout_seconds=5.0
    )
    assert result.success is True
    assert "190" in result.output

    from_import = await RestrictedSandbox().run(
        "from math import factorial\nprint(factorial(5))", timeout_seconds=5.0
    )
    assert from_import.success is True
    assert "120" in from_import.output


@pytest.mark.asyncio
async def test_restricted_sandbox_blocks_unsafe_imports() -> None:
    """Importing os/sys/subprocess is refused even with imports enabled."""
    for module in ("os", "sys", "subprocess"):
        result = await RestrictedSandbox().run(f"import {module}", timeout_seconds=5.0)
        assert result.success is False
        assert "not permitted" in (result.error or "")


@pytest.mark.asyncio
async def test_restricted_sandbox_import_does_not_reopen_escape() -> None:
    """An imported safe module cannot be traversed into a forbidden module."""
    result = await RestrictedSandbox().run(
        "import uuid\nprint(uuid.os.getcwd())", timeout_seconds=5.0
    )
    assert result.success is False
    assert "getcwd" not in result.output


def _fake_docker_client(exit_code: int, logs: bytes) -> tuple[Any, MagicMock]:
    """Return a fake docker client and the container mock it produces."""
    container = MagicMock()
    container.wait.return_value = {"StatusCode": exit_code}
    container.logs.return_value = logs
    client = MagicMock()
    client.containers.run.return_value = container
    return client, container


@pytest.mark.asyncio
async def test_container_sandbox_applies_isolation_flags() -> None:
    """The container backend passes the hardening flags to docker run."""
    client, container = _fake_docker_client(exit_code=0, logs=b"42\n")
    sandbox = ContainerSandbox(client=client, mem_limit="128m", pids_limit=64, cpus=0.25)

    result = await sandbox.run("print(6 * 7)", timeout_seconds=5.0)

    assert result.success is True
    assert result.output == "42"
    kwargs = client.containers.run.call_args.kwargs
    assert kwargs["network_disabled"] is True
    assert kwargs["read_only"] is True
    assert kwargs["cap_drop"] == ["ALL"]
    assert kwargs["security_opt"] == ["no-new-privileges:true"]
    assert kwargs["mem_limit"] == "128m"
    assert kwargs["pids_limit"] == 64
    assert kwargs["nano_cpus"] == 250_000_000
    assert kwargs["user"] == "nobody"
    container.remove.assert_called_once_with(force=True)


@pytest.mark.asyncio
async def test_container_sandbox_reports_nonzero_exit_as_error() -> None:
    """A non-zero container exit becomes a failed SandboxResult carrying the logs."""
    client, _ = _fake_docker_client(exit_code=1, logs=b"Traceback: boom")
    sandbox = ContainerSandbox(client=client)

    result = await sandbox.run("raise ValueError('boom')", timeout_seconds=5.0)

    assert result.success is False
    assert "boom" in (result.error or "")


@pytest.mark.asyncio
async def test_container_sandbox_times_out() -> None:
    """A docker wait timeout is surfaced as a timeout error and the container killed."""
    container = MagicMock()
    container.wait.side_effect = Exception("Read timed out")
    client = MagicMock()
    client.containers.run.return_value = container
    sandbox = ContainerSandbox(client=client)

    result = await sandbox.run("while True: pass", timeout_seconds=0.5)

    assert result.success is False
    assert result.error == "Execution timed out."
    container.kill.assert_called_once()


def test_create_sandbox_selects_backend() -> None:
    """create_sandbox honours settings.code_sandbox."""
    assert isinstance(create_sandbox(Settings(code_sandbox="restricted")), RestrictedSandbox)
    assert isinstance(create_sandbox(Settings(code_sandbox="container")), ContainerSandbox)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("code", "expected"),
    [
        ("total = 0\nfor i in range(5):\n    total += i\nprint(total)", "10"),
        ("d = {}\nd['k'] = 1\nprint(d)", "{'k': 1}"),
        ("a = [1, 2, 3]\na[1] = 9\nprint(a)", "[1, 9, 3]"),
        (
            "class P:\n    def __init__(self, n):\n        self.n = n\n"
            "    def double(self):\n        return self.n * 2\nprint(P(4).double())",
            "8",
        ),
        ("print(hasattr('x', 'upper'), bin(10), hex(255))", "True 0b1010 0xff"),
        ("n = 0\nwhile n < 3:\n    n += 1\nprint(n)", "3"),
    ],
)
async def test_restricted_sandbox_runs_common_llm_code(code: str, expected: str) -> None:
    """Patterns LLMs write constantly (+=, item assignment, classes) are supported."""
    result = await RestrictedSandbox().run(code, timeout_seconds=10.0)
    assert result.success is True, result.error
    assert expected in result.output


@pytest.mark.asyncio
async def test_restricted_sandbox_supports_datetime_strptime() -> None:
    """datetime.strptime lazily imports _strptime from C; date maths must still work."""
    code = (
        "from datetime import datetime\n"
        "a = datetime.strptime('2024-01-01', '%Y-%m-%d')\n"
        "b = datetime.strptime('2024-12-25', '%Y-%m-%d')\n"
        "print((b - a).days)"
    )
    result = await RestrictedSandbox().run(code, timeout_seconds=10.0)
    assert result.success is True, result.error
    assert result.output == "359"


@pytest.mark.asyncio
async def test_restricted_sandbox_reports_trailing_expression() -> None:
    """A bare last expression is reported like a REPL (models often omit print)."""
    code = (
        "def fib(n):\n    a, b = 0, 1\n    for _ in range(n):\n"
        "        a, b = b, a + b\n    return a\nfib(20)"
    )
    result = await RestrictedSandbox().run(code, timeout_seconds=10.0)
    assert result.success is True
    assert result.output == "6765"


@pytest.mark.asyncio
async def test_restricted_sandbox_does_not_leak_loop_underscore() -> None:
    """A top-level `for _ in ...` loop variable is not reported as output."""
    result = await RestrictedSandbox().run(
        "for _ in range(3):\n    pass\nprint('ok')", timeout_seconds=10.0
    )
    assert result.output == "ok"


@pytest.mark.asyncio
async def test_restricted_sandbox_explains_empty_output() -> None:
    """Code that prints nothing says so instead of returning an empty string."""
    result = await RestrictedSandbox().run("def f():\n    return 1", timeout_seconds=10.0)
    assert result.success is True
    assert "print()" in result.output


@pytest.mark.asyncio
async def test_restricted_sandbox_blocks_module_writes_and_getattr_escape() -> None:
    """Writes to modules and getattr traversal into modules stay blocked."""
    write = await RestrictedSandbox().run("math.pi = 3", timeout_seconds=10.0)
    assert write.success is False
    escape = await RestrictedSandbox().run("getattr(json, 'codecs')", timeout_seconds=10.0)
    assert escape.success is False
    assert "not permitted" in (escape.error or "")


def test_trailing_assignment_is_reported_when_nothing_printed() -> None:
    """`result = 2**100 // 3` reports the value instead of 'no output'."""
    assert _run_code("result = 2**100 // 3") == "result = 422550200076076467165567735125"
    assert _run_code("x = 5\nx += 2") == "x = 7"
    assert _run_code("print(1)\ny = 3") == "1"  # printed output wins


@pytest.mark.parametrize(
    ("code", "expected"),
    [
        ("def main():\n    print(42)\nmain()", "42"),
        ("print(1)\ndef f():\n    print(2)\nf()\nprint(3)", "1\n2\n3"),
        ("class A:\n    def show(self):\n        print('in method')\nA().show()", "in method"),
        (
            "def fact(n):\n    print('n =', n)\n    return 1 if n <= 1 else n * fact(n - 1)\n"
            "print(fact(3))",
            "n = 3\nn = 2\nn = 1\n6",
        ),
    ],
)
def test_print_inside_functions_is_collected_in_order(code: str, expected: str) -> None:
    """print() in a function or method used to be dropped: each scope had its own collector."""
    assert _run_code(code) == expected


@pytest.mark.parametrize(
    "code",
    [
        'def main():\n    print(42)\n\nif __name__ == "__main__":\n    main()',
        'def main():\n    print(42)\n\nif "__main__" == __name__:\n    main()',
    ],
)
def test_main_guard_programs_run(code: str) -> None:
    """Generated programs end with a main guard; the sandbox is the main program."""
    assert _run_code(code) == "42"


def test_other_uses_of_dunder_name_stay_refused() -> None:
    """Only the exact main guard is rewritten; __name__ itself is still off-limits."""
    with pytest.raises(SyntaxError):
        _run_code("print(__name__)")


@pytest.mark.parametrize(
    ("code", "expected"),
    [
        # Live case C18: the counting idiom used to be a compile error.
        (
            "counts = {}\nfor w in 'a b a c a'.split():\n"
            "    counts[w] = counts.get(w, 0)\n    counts[w] += 1\nprint(counts)",
            "{'a': 3, 'b': 1, 'c': 1}",
        ),
        ("xs = [1, 2]\nxs[0] += 10\nxs[-1] *= 3\nprint(xs)", "[11, 6]"),
        ("grid = [[0, 0]]\ngrid[0][1] += 5\nprint(grid)", "[[0, 5]]"),
        ("d = {'k': 'a'}\nd['k'] += 'b'\nprint(d['k'])", "ab"),
        ("class C:\n    n = 1\nc = C()\nc.n += 4\nprint(c.n)", "5"),
        (
            "def tally(words):\n    seen = {}\n    for w in words:\n"
            "        seen.setdefault(w, 0)\n        seen[w] += 1\n    return seen\n"
            "print(tally(['x', 'x']))",
            "{'x': 2}",
        ),
    ],
)
def test_augmented_assignment_to_items_and_attributes(code: str, expected: str) -> None:
    """`d[k] += 1`, `xs[i] *= 3` and `obj.n += 1` work as in Python."""
    assert _run_code(code) == expected


def test_augmented_item_assignment_evaluates_the_key_once() -> None:
    """Like Python, the container and key expressions run once, not twice."""
    code = (
        "calls = []\ndef key():\n    calls.append(1)\n    return 'k'\n"
        "d = {'k': 1}\nd[key()] += 1\nprint(d['k'], len(calls))"
    )
    assert _run_code(code) == "2 1"


def test_augmented_assignment_keeps_private_attributes_blocked() -> None:
    """The rewrite changes no policy: underscore attributes stay refused."""
    with pytest.raises(SyntaxError):
        _run_code("class C:\n    pass\nc = C()\nc._n += 1")


# --- read-only workspace open() ----------------------------------------------


def _workspace(tmp_path: Any) -> Any:
    """A workspace root inside tmp_path, so tmp_path itself is 'outside' it."""
    root = (tmp_path / "ws").resolve()
    root.mkdir()
    return root


@pytest.mark.asyncio
async def test_restricted_sandbox_reads_workspace_files(tmp_path: Any) -> None:
    """The exact code qwen2.5:7b wrote for "read README.md, then count" now runs.

    Without open() it failed with NameError and the model stated a made-up count.
    """
    root = _workspace(tmp_path)
    (root / "README.md").write_text("memory tiers: memory, Memory, memory\n", encoding="utf-8")
    code = (
        "with open('README.md', 'r') as file:\n"
        "    content = file.read()\n"
        "content.count('memory')"
    )
    result = await RestrictedSandbox(allowed_root=root).run(code, timeout_seconds=10.0)
    assert result.success is True, result.error
    assert result.output == "3"


@pytest.mark.parametrize(
    ("code", "error"),
    [
        ("open('notes.txt', 'w')", "read-only"),
        ("open('notes.txt', 'a')", "read-only"),
        ("open('notes.txt', 'r+')", "read-only"),
        ("open('../outside.txt').read()", "Access denied"),
        ("open('.env').read()", "hidden files"),
        ("open('.git/config').read()", "hidden files"),
        ("open('missing.txt').read()", "File not found"),
        ("open('data.bin').read()", "binary file"),
        ("open('big.txt').read()", "1MB"),
        ("open(3)", "path relative to the Quietpost workspace"),
    ],
)
def test_workspace_open_is_read_only_and_confined(tmp_path: Any, code: str, error: str) -> None:
    """Writes, traversal, hidden paths, binaries and oversized files are refused."""
    root = _workspace(tmp_path)
    (root / "notes.txt").write_text("keep me", encoding="utf-8")
    (root / ".env").write_text("SECRET=1", encoding="utf-8")
    (root / ".git").mkdir()
    (root / ".git" / "config").write_text("[core]", encoding="utf-8")
    (root / "data.bin").write_bytes(b"abc\x00def")
    (root / "big.txt").write_bytes(b"a" * 1_048_577)
    (tmp_path / "outside.txt").write_text("outside", encoding="utf-8")

    with pytest.raises((OSError, TypeError)) as exc_info:
        _run_code(code, root)
    assert error in str(exc_info.value)
    assert (root / "notes.txt").read_text(encoding="utf-8") == "keep me"


def test_workspace_open_refuses_absolute_paths_outside(tmp_path: Any) -> None:
    """An absolute path to a real file outside the workspace is denied."""
    root = _workspace(tmp_path)
    outside = tmp_path / "outside.txt"
    outside.write_text("outside", encoding="utf-8")
    with pytest.raises(OSError, match="Access denied"):
        _run_code(f"open({str(outside)!r}).read()", root)


def test_workspace_open_refuses_symlink_escape(tmp_path: Any) -> None:
    """A symlink inside the workspace that points outside it is denied."""
    root = _workspace(tmp_path)
    outside = tmp_path / "outside.txt"
    outside.write_text("outside", encoding="utf-8")
    try:
        (root / "link.txt").symlink_to(outside)
    except OSError:
        pytest.skip("creating symlinks is not permitted here")
    with pytest.raises(OSError, match="Access denied"):
        _run_code("open('link.txt').read()", root)


def test_a_path_has_a_limit(tmp_path: Any) -> None:
    root = _workspace(tmp_path)
    assert resolve_workspace_path(root, "a/" * (MAX_PATH_CHARS // 2)).is_relative_to(root)
    with pytest.raises(OSError, match="The path is too long: 4,097 characters"):
        resolve_workspace_path(root, "a" * (MAX_PATH_CHARS + 1))


def test_a_link_that_leads_back_to_itself_is_a_read_error(tmp_path: Any) -> None:
    """Python 3.12 raises RuntimeError for one, which a program that catches OSError misses."""
    root = _workspace(tmp_path)
    loop, back = root / "loop", root / "back"
    if sys.platform == "win32":  # a junction needs no special rights, unlike a symlink
        import _winapi

        back.mkdir()
        _winapi.CreateJunction(str(back), str(loop))
        back.rmdir()
        _winapi.CreateJunction(str(loop), str(back))
    else:
        loop.symlink_to(back)
        back.symlink_to(loop)
    code = "try:\n    open('loop')\nexcept OSError as error:\n    print('caught:', error)"
    assert _run_code(code, root).startswith("caught: ")
    with pytest.raises(OSError):
        resolve_workspace_path(root, "loop/notes.txt").stat()


def test_workspace_open_reads_like_open(tmp_path: Any) -> None:
    """Text mode translates CRLF line endings; 'rb' returns bytes; lines iterate."""
    root = _workspace(tmp_path)
    (root / "data.csv").write_bytes(b"name,score\r\nada,3\r\nsam,4\r\n")
    assert _run_code("print(len(open('data.csv').readlines()))", root) == "3"
    assert _run_code("print(open('data.csv', 'rb').read()[:4])", root) == "b'name'"
    code = (
        "total = 0\n"
        "for line in open('data.csv', encoding='utf-8').readlines()[1:]:\n"
        "    total += int(line.strip().split(',')[1])\n"
        "print(total)"
    )
    assert _run_code(code, root) == "7"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("raised", "caught"),
    [
        (FileNotFoundError(2, "No such file or directory"), "FileNotFoundError"),
        (PermissionError("hidden files cannot be opened"), "PermissionError"),
        (ValueError("embedded null byte"), "ValueError"),
        # These can't be made from a message alone, unlike the kind of error that they are.
        (UnicodeEncodeError("utf-8", chr(0xD800), 0, 1, "surrogates not allowed"), "UnicodeError"),
        (UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid start byte"), "UnicodeError"),
    ],
)
async def test_a_failed_read_is_the_same_kind_of_error_in_the_program(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, raised: Exception, caught: str
) -> None:
    def read(root: Path, name: str) -> bytes:
        raise raised

    monkeypatch.setattr("quietpost.tools.sandbox._read_for_code", read)
    code = "try:\n    open('a.txt')\nexcept (OSError, ValueError) as error:\n    print(type(error), error)"
    result = await RestrictedSandbox(allowed_root=tmp_path).run(code, timeout_seconds=20.0)
    assert (result.output, result.error) == (f"<class '{caught}'> {raised}", None)


@pytest.mark.asyncio
async def test_a_name_that_no_file_can_have_is_a_read_error(tmp_path: Path) -> None:
    """Linux can't write half a surrogate pair as a name, and no system a null."""
    code = (
        "for name in (chr(0xD800), 'a' + chr(0)):\n    try:\n        open(name)\n"
        "    except (OSError, ValueError):\n        print('caught')"
    )
    result = await RestrictedSandbox(allowed_root=tmp_path).run(code, timeout_seconds=20.0)
    assert (result.output, result.error) == ("caught\ncaught", None)


@pytest.mark.asyncio
async def test_sandbox_without_workspace_has_no_open() -> None:
    """A sandbox built without a workspace root still has no file access at all."""
    result = await RestrictedSandbox().run("open('README.md')", timeout_seconds=10.0)
    assert result.success is False
    assert "open" in (result.error or "")


def test_create_sandbox_gives_restricted_backend_the_workspace(tmp_path: Any) -> None:
    """Only the restricted backend reads the workspace; python_exec describes each."""
    from quietpost.tools.builtin.code_exec import CodeExecutionTool

    restricted = create_sandbox(Settings(code_sandbox="restricted", allowed_root=tmp_path))
    container = create_sandbox(Settings(code_sandbox="container", allowed_root=tmp_path))
    assert restricted.reads_workspace is True
    assert container.reads_workspace is False

    reads = CodeExecutionTool.from_settings(Settings(code_sandbox="restricted"))
    no_files = CodeExecutionTool.from_settings(Settings(code_sandbox="container"))
    assert "read workspace files with open()" in reads.schema.description
    assert "No file access" in no_files.schema.description
    assert reads.schema.name == no_files.schema.name == "python_exec"


@pytest.mark.asyncio
async def test_a_program_ends_with_its_call(monkeypatch: pytest.MonkeyPatch) -> None:
    """The limit per tool call can be shorter than the one per program."""
    from quietpost.tools import sandbox
    from quietpost.tools.builtin.code_exec import CodeExecutionTool
    from quietpost.tools.registry import ToolRegistry

    started: list[subprocess.Popen[bytes]] = []
    start_worker = sandbox._start_worker

    def start(code: str) -> "subprocess.Popen[bytes]":
        started.append(start_worker(code))
        return started[-1]

    monkeypatch.setattr(sandbox, "_start_worker", start)
    settings = Settings(tool_timeout_seconds=3.0, code_exec_timeout_seconds=60.0)
    registry = ToolRegistry(settings)
    registry.register(CodeExecutionTool.from_settings(settings))
    result = await registry.execute("python_exec", code="while True:\n    pass")
    assert (result.success, result.error) == (False, "Execution timed out.")
    try:
        assert started[0].wait(10) != 0
    finally:
        started[0].kill()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("code", "outside"),
    [
        ("print(open('a.txt').read())", True),
        ("int(open('a.txt').read())", True),  # the error quotes the file
        ("print(2 + 2)", False),
        ("print(open('missing.txt').read())", False),
    ],
)
async def test_the_sandbox_says_when_code_read_a_file(
    tmp_path: Path, code: str, outside: bool
) -> None:
    (tmp_path / "a.txt").write_text("hello", encoding="utf-8")
    result = await RestrictedSandbox(allowed_root=tmp_path).run(code, timeout_seconds=10.0)
    assert result.outside is outside


@pytest.mark.asyncio
async def test_a_table_is_read_by_the_names_of_its_columns() -> None:
    table = "item,amount\nlamp,1250\n\"desk, oak\",3480\n"
    code = "import csv\nprint(sum(int(r['amount']) for r in csv.DictReader(result_1.splitlines())))"
    result = await RestrictedSandbox().run(code, 10.0, {"result_1": table})
    assert (result.output, result.error) == ("4730", None)


@pytest.mark.asyncio
async def test_code_can_use_a_text_by_name() -> None:
    """As a string, whatever it holds: it is never run as code."""
    text = "it's \"quoted\"\n'''\nprint('ran')"
    result = await RestrictedSandbox().run(
        "print(len(result_1), type(result_1) is str)", 10.0, {"result_1": text}
    )
    assert (result.output.strip(), result.error) == (f"{len(text)} True", None)


async def _run_the_container_command(code: str, texts: dict[str, str]) -> tuple[str, str]:
    """Run what the container would, with this Python and no container: (output, error)."""
    client, _ = _fake_docker_client(exit_code=0, logs=b"ok")
    result = await ContainerSandbox(client=client).run(code, 5.0, texts)
    assert result.outside is bool(texts)
    command = client.containers.run.call_args.kwargs["command"]
    assert command[0] == "python"
    done = subprocess.run(
        [sys.executable, "-X", "utf8", *command[1:]], capture_output=True, encoding="utf-8", timeout=60
    )
    return done.stdout.strip(), done.stderr


@pytest.mark.asyncio
async def test_container_sandbox_gets_the_texts_as_strings() -> None:
    """Whatever they hold: they are never run as code."""
    text = "it's \"quoted\"\n'''\nprint('ran') ₹ हिन्दी \\n"
    output, error = await _run_the_container_command("print(repr(result_1))", {"result_1": text})
    assert (ast.literal_eval(output), error) == (text, "")


@pytest.mark.asyncio
@pytest.mark.parametrize("texts", [{}, {"result_1": "one two"}], ids=["no text", "a text"])
async def test_container_code_may_start_with_a_future_import(texts: dict[str, str]) -> None:
    """Python takes that line only at the top, so nothing may be put in front of the code."""
    code = (
        '"""A program."""\nfrom __future__ import annotations\n\n'
        "def words(text: Undefined) -> int:\n    return len(text.split())\n\n"
        "if __name__ == '__main__':\n    print(words(globals().get('result_1', '')))\n"
    )
    assert await _run_the_container_command(code, texts) == (str(2 if texts else 0), "")


@pytest.mark.asyncio
async def test_an_error_in_container_code_names_its_own_line() -> None:
    _, error = await _run_the_container_command("x = 1\nprint(1 / 0)", {"result_1": "a\nb"})
    assert '"<python_exec>", line 2' in error and "ZeroDivisionError" in error


@pytest.mark.asyncio
async def test_a_container_that_can_not_be_removed_is_reported() -> None:
    """Its record holds the code and the texts, so someone has to know that it is still there."""
    client, container = _fake_docker_client(exit_code=0, logs=b"42")
    container.id = "abc123"
    container.remove.side_effect = RuntimeError("the daemon went away")
    with structlog.testing.capture_logs() as logs:
        result = await ContainerSandbox(client=client).run("print(42)", 5.0, {"result_1": "private"})
    assert (result.success, result.output) == (True, "42")
    (entry,) = [log for log in logs if log["event"] == "sandbox_container_left"]
    assert (entry["container"], entry["log_level"]) == ("abc123", "warning")
    assert "private" not in str(logs)


@pytest.mark.asyncio
async def test_container_sandbox_refuses_a_text_too_long_for_one_argument() -> None:
    client, _ = _fake_docker_client(exit_code=0, logs=b"ok")
    result = await ContainerSandbox(client=client).run("print(1)", 5.0, {"result_1": "x" * 100_000})
    assert "too long" in (result.error or "")
    client.containers.run.assert_not_called()


# --- programs run as they do in Python -----------------------------------------------------

# One or more for each module that a program may import, and for what the guards replace.
PROGRAMS = {
    "math": "import math, cmath\nprint(math.sqrt(2), math.comb(5, 2), math.pi, cmath.sqrt(-1))",
    "statistics": (
        "import statistics\ndata = [2, 4, 4, 5, 9]\n"
        "print(statistics.mean(data), statistics.stdev(data), statistics.quantiles(data))\n"
        "print(statistics.NormalDist(5, 2).cdf(6), statistics.multimode('aabb'))"
    ),
    "random": (
        "import random\nrandom.seed(7)\nxs = list(range(9))\nrandom.shuffle(xs)\n"
        "print(xs, random.choice('abc'), random.gauss(0, 1), random.sample(xs, 3))\n"
        "random.seed('seven')\nprint(random.random(), random.Random(b'x').randint(1, 99))"
    ),
    "decimal": (
        "from decimal import Decimal, getcontext, localcontext, ROUND_HALF_UP\n"
        "getcontext().prec = 40\nprint(Decimal(1) / 7)\n"
        "with localcontext() as c:\n    c.prec = 5\n    print(Decimal(2).sqrt())\n"
        "print(Decimal('2.675').quantize(Decimal('0.01'), rounding=ROUND_HALF_UP))"
    ),
    "fractions": (
        "from fractions import Fraction\nfrom decimal import Decimal\n"
        "print(Fraction(3, 4) + Fraction('1/6'), Fraction(Decimal('0.125')), Fraction(1, 3) ** 2)"
    ),
    "json": (
        "import json\nclass E(json.JSONEncoder):\n    def default(self, o):\n        return sorted(o)\n"
        "print(json.dumps({'b': {3, 1}, 'a': None}, cls=E, sort_keys=True, indent=1))\n"
        "try:\n    json.loads('{')\nexcept json.decoder.JSONDecodeError as error:\n    print(error, error.pos)\n"
        "print(json.loads('[1, 2.5, {\"x\": true}]', parse_float=str))"
    ),
    "csv": (
        "import csv\nclass Out:\n    def write(self, text):\n        print(repr(text))\n"
        "writer = csv.writer(Out())\nwriter.writerow(['a, b', 1])\n"
        "print(list(csv.DictReader(['x,y', '1,\"2,3\"'])), csv.Sniffer().sniff('a;b\\nc;d').delimiter)"
    ),
    "datetime": (
        "from datetime import date, datetime, timedelta, timezone\n"
        "day = datetime.strptime('25 Dec 2026 07:05', '%d %b %Y %H:%M')\n"
        "print(day.isoformat(), day.strftime('%A %j'), (day - datetime(2026, 1, 1)).days)\n"
        "print(day.replace(tzinfo=timezone(timedelta(hours=5.5))), date.fromisoformat('2026-02-28') + timedelta(1))"
    ),
    "itertools": (
        "import itertools as it\nprint(list(it.accumulate([1, 2, 3])), list(it.combinations('abc', 2)))\n"
        "print([(k, len(list(g))) for k, g in it.groupby('aabccc')], list(it.islice(it.count(5, 5), 3)))"
    ),
    "functools": (
        "import functools\n@functools.lru_cache(maxsize=None)\ndef fib(n):\n"
        "    return n if n < 2 else fib(n - 1) + fib(n - 2)\n"
        "print(fib(80), fib.cache_info().hits, functools.reduce(lambda a, b: a * b, [1, 2, 3, 4]))\n"
        "class C:\n    @functools.cached_property\n    def slow(self):\n        print('once')\n        return 5\n"
        "    double = functools.partialmethod(lambda self, by: self.slow * by, 2)\n"
        "c = C()\nprint(c.slow, c.slow, c.double(), functools.partial(pow, 2)(10))\n"
        "print(sorted([3, 1, 2], key=functools.cmp_to_key(lambda a, b: b - a)))"
    ),
    "wraps": (
        "import functools\ndef logged(f):\n    @functools.wraps(f)\n    def inner(*args, **kwargs):\n"
        "        print('calling', args, kwargs)\n        return f(*args, **kwargs)\n    return inner\n"
        "@logged\ndef add(a, b=1):\n    return a + b\nprint(add(2, b=3))"
    ),
    "total_ordering": (
        "import functools\n@functools.total_ordering\nclass V:\n    def __init__(self, n):\n        self.n = n\n"
        "    def __eq__(self, other):\n        return self.n == other.n\n"
        "    def __lt__(self, other):\n        return self.n < other.n\nprint(V(1) <= V(2), V(3) > V(4))"
    ),
    "operator": (
        "import operator\nfrom operator import attrgetter, itemgetter, methodcaller\n"
        "class P:\n    def __init__(self, x, y):\n        self.x, self.y = x, y\n"
        "    def far(self, times):\n        return (self.x + self.y) * times\n"
        "ps = [P(3, 1), P(1, 2)]\nprint([p.x for p in sorted(ps, key=attrgetter('x'))])\n"
        "print(attrgetter('x', 'y')(ps[0]), methodcaller('far', times=2)(ps[1]), itemgetter(1, 0)('ab'))\n"
        "print(attrgetter('real.numerator')(7), operator.mul(6, 7))"
    ),
    "re": (
        "import re\ntext = 'Order 12 on 2026-12-25, order 7'\n"
        "print(re.findall(r'\\d+', text), re.sub(r'(?i)order (\\d+)', r'#\\1', text))\n"
        "print(re.sub(r'\\d+', lambda m: str(int(m.group()) * 2), 'a1 b22'))\n"
        "m = re.search(r'(?P<y>\\d{4})-(?P<m>\\d\\d)', text)\nprint(m.group('y'), m.groupdict(), m.span())"
    ),
    "string": (
        "import string\nprint(string.ascii_lowercase[:3], string.capwords('a bc'), string.punctuation[:4])\n"
        "print(string.Template('$who owes ${sum}').substitute(who='Sam', sum=5))\n"
        "print(string.Formatter().format('{0:>5}|{name!r}|{0.real}', 7, name='x'))"
    ),
    "textwrap": (
        "import textwrap\nprint(textwrap.fill('one two three four', width=9))\n"
        "print(textwrap.dedent('  a\\n    b'), textwrap.shorten('one two three', 9))"
    ),
    "collections": (
        "import collections\nfrom collections import Counter, OrderedDict, defaultdict, deque, namedtuple\n"
        "print(Counter('abracadabra').most_common(2), deque([1, 2, 3], maxlen=2))\n"
        "d = defaultdict(list)\nd['a'].append(1)\nP = namedtuple('P', 'x y', defaults=[0])\n"
        "print(dict(d), P(1), P(5), collections.ChainMap({'a': 1}, {'b': 2})['b'])\n"
        "print(isinstance({}, collections.abc.Mapping), OrderedDict(a=1), collections.UserDict(a=1).copy())"
    ),
    "collections.abc": (
        "from collections.abc import Iterable, Mapping\nimport collections.abc\n"
        "print(isinstance([], Iterable), issubclass(dict, collections.abc.Mapping), isinstance('', Mapping))"
    ),
    "heapq and bisect": (
        "import heapq, bisect\nh = [5, 1, 4]\nheapq.heapify(h)\nheapq.heappush(h, 0)\n"
        "print(heapq.heappop(h), heapq.nlargest(2, h), list(heapq.merge([1, 4], [2, 3])))\n"
        "xs = [1, 3, 5]\nbisect.insort(xs, 4)\nprint(xs, bisect.bisect_left(xs, 3))"
    ),
    "calendar": (
        "import calendar\nprint(calendar.month(2026, 12), calendar.monthrange(2028, 2), calendar.isleap(2100))\n"
        "print(calendar.month_name[12], calendar.day_abbr[0], calendar.mdays[2])"
    ),
    "uuid": (
        "import uuid\nprint(uuid.uuid5(uuid.NAMESPACE_DNS, 'a.example'), uuid.uuid3(uuid.NAMESPACE_URL, 'x'))\n"
        "print(len(str(uuid.uuid4())), uuid.uuid1().version, uuid.UUID(int=5).hex)"
    ),
    "hashlib": (
        "import hashlib\nfor name in ('md5', 'sha1', 'sha256', 'sha512', 'sha3_256', 'blake2b'):\n"
        "    print(name, hashlib.new(name, b'x').hexdigest()[:12])\n"
        "print(hashlib.sha256(b'x').hexdigest()[:8], hashlib.pbkdf2_hmac('sha256', b'p', b's', 2).hex()[:8])"
    ),
    "base64": "import base64\nprint(base64.b64encode(b'hi there'), base64.b32decode('MFRGG==='), base64.b85encode(b'x'))",
    "unicodedata": (
        "import unicodedata\nprint(unicodedata.name('A'), len(unicodedata.normalize('NFD', chr(233))))"
    ),
    "typing": (
        "from typing import Any, Callable, Dict, List, NamedTuple, Optional, Tuple, TypeVar, Union, cast\n"
        "T = TypeVar('T')\nPair = NamedTuple('Pair', [('left', int), ('right', str)])\n"
        "def first(xs: List[T], default: Optional[T] = None, how: Callable[[int], Any] = str) -> Union[T, None]:\n"
        "    return xs[0] if xs else default\nprint(first([3]), Pair(1, 'b'), cast(Dict[str, Tuple[int, ...]], 5))\n"
        "def kind(cls: type[int]) -> list[int]:\n    return [cls(5)]\nprint(kind(int))"
    ),
    "enum": (
        "from enum import Enum, Flag, IntEnum, auto, unique\n@unique\nclass Colour(Enum):\n    RED = auto()\n    BLUE = auto()\n"
        "class Size(IntEnum):\n    S = 1\n    L = 3\nclass Right(Flag):\n    READ = auto()\n    WRITE = auto()\n"
        "print(Colour.BLUE, Colour['RED'].value, Colour(2).name, [c.name for c in Colour], Size.L > Size.S)\n"
        "print(Right.READ | Right.WRITE, Enum('Animal', 'CAT DOG').DOG.value)"
    ),
    "time": (
        "import time\nstart = time.perf_counter()\ntime.sleep(0.01)\nprint(time.perf_counter() > start)\n"
        "print(time.strftime('%Y-%m-%d', time.gmtime(0)), time.strptime('2026', '%Y').tm_year)\n"
        "print(time.localtime(86400 * 200)[:5], time.timezone)"
    ),
    "format": (
        "print('{} {} {}'.format(1, 'b', None), '{0:>8.2f}|{0:<8}|{1:^7}'.format(3.14159, 'mid'))\n"
        "print('{:,} {:+d} {:%} {:#x} {:e}'.format(1234567, 5, 0.25, 255, 12345.678))\n"
        "print('{name!r:>6} {0[1]} {1[key]}'.format([1, 2], {'key': 'v'}, name='x'))\n"
        "print('{0.real} {0.imag} {{}}'.format(3 + 4j), '{:{w}.{p}}'.format(2 / 3, w=9, p=3))\n"
        "print('{a}-{b}'.format_map({'a': 1, 'b': 2}), list(map('<{}>'.format, 'ab')), str.format('{:03d}', 7))"
    ),
    "format, a kind of str of its own": (
        "class Shout(str):\n    def loud(self):\n        return self.upper()\n"
        "    def format(self, *args):\n        return super().format(*args).upper()\n"
        "print(Shout('{}!').format('x'), Shout('ab').loud(), Shout('{0.real}').format(5))"
    ),
    "type": (
        "class A:\n    pass\nclass B(A):\n    pass\nb = B()\n"
        "print(type(5) is int, type(b) == B, type(b) is A, type(None), type(type(5)) is type, type(b) in (A, B))\n"
        "print(isinstance(int, type), isinstance(5, type), isinstance(B, (str, type)), issubclass(B, A), type)\n"
        "print(type(ValueError('x')), type(lambda: 0) == type(kind := print), {type(1): 'int'}[int])"
    ),
    "a missing attribute": (
        "try:\n    [].push(1)\nexcept AttributeError as error:\n    print(error)\n"
        "print(getattr([], 'push', 'none'), hasattr([], 'append'), hasattr([], 'push'))\n"
        "import math\ntry:\n    math.squareroot(4)\nexcept AttributeError as error:\n    print(error)"
    ),
    "classes": (
        "class Shape:\n    sides = 0\n    def __init__(self, name):\n        self.name = name\n"
        "    @property\n    def label(self):\n        return self.name + ' ' + str(self.sides)\n"
        "    @staticmethod\n    def unit():\n        return 'cm'\n    @classmethod\n    def make(cls):\n        return cls('made')\n"
        "class Square(Shape):\n    sides = 4\n    def grow(self):\n        self.sides += 1\n        return super().unit()\n"
        "s = Square.make()\nprint(s.label, s.grow(), s.label, Shape.unit())"
    ),
    "errors": (
        "class Mine(ValueError):\n    pass\ndef f():\n    try:\n        raise Mine('no')\n    except ValueError as error:\n"
        "        return repr(error), error.args\n    finally:\n        print('always')\nprint(f())"
    ),
    "functions": (
        "def outer(*args, sep='-', **more):\n    return sep.join(str(a) for a in args) + str(more)\n"
        "numbers = [n * n for n in range(10) if n % 2]\nprint(outer(1, 2, sep='+', x=3), numbers, {n: n for n in 'ab'})\n"
        "def count(n):\n    while n:\n        yield n\n        n -= 1\nprint(list(count(3)), sum(count(4)), max(numbers, key=lambda n: -n))\n"
        "if (size := len(numbers)) > 3:\n    print(f'{size=} {size:>4} {2 / 3:.3f}', sep='', end='!\\n')"
    ),
    "encodings": (
        "text = chr(0x20AC) + ' ' + chr(0xDF)\nfor name in ['utf-8', 'cp1252', 'utf-16', 'iso8859-15', 'cp437']:\n"
        "    print(name, text.encode(name, errors='replace'))"
    ),
    "encodings that the code names": (
        "print(b'\\x80'.decode('cp1252') == chr(0x20AC), str(b'\\xe1', encoding='iso-8859-7') == chr(0x3B1))\n"
        "print('b\\xfccher.example'.encode('idna'), 'a\\n'.encode('unicode_escape'), b'\\xe1'.decode('1253') == chr(0x3B1))"
    ),
    "a workspace file": (
        "with open('sales.csv', encoding='utf-8') as file:\n    rows = [line.split(',') for line in file.read().splitlines()]\n"
        "print(sum(int(row[1]) for row in rows[1:]), open('sales.csv').readline().strip())"
    ),
}


def _in_plain_python(code: str) -> str:
    printed = io.StringIO()
    with contextlib.redirect_stdout(printed):
        exec(compile(code, "<plain>", "exec"), {"__name__": "program"})  # noqa: S102
    return printed.getvalue().strip()


@pytest.mark.asyncio
async def test_programs_run_as_in_python(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "sales.csv").write_text("item,amount\nlamp,1250\ndesk,3480\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    box, places = RestrictedSandbox(allowed_root=tmp_path), asyncio.Semaphore(6)

    async def run(code: str) -> str:
        async with places:
            result = await box.run(code, 30)
        return result.output if result.success else f"FAILED {result.error}"

    outputs = await asyncio.gather(*(run(code) for code in PROGRAMS.values()))
    in_python = [_in_plain_python(code) for code in PROGRAMS.values()]
    assert dict(zip(PROGRAMS, outputs, strict=True)) == dict(zip(PROGRAMS, in_python, strict=True))


def test_every_module_has_a_program() -> None:
    code = "\n".join(PROGRAMS.values())
    missing = {name for name in SAFE_MODULES if not re.search(rf"(import|from) [\w, ]*\b{name}\b", code)}
    assert missing == set()


@pytest.mark.asyncio
async def test_json_reads_bytes_in_each_of_its_encodings() -> None:
    """It finds out by itself which one it is, so the code names none of them."""
    names = ("utf-8", "utf-8-sig", "utf-16", "utf-16-le", "utf-16-be", "utf-32", "utf-32-le", "utf-32-be")
    code = f"import json\nfor raw in {['[1]'.encode(name) for name in names]}:\n    print(json.loads(raw))"
    result = await RestrictedSandbox().run(code, timeout_seconds=20.0)
    assert (result.output, result.error) == ("\n".join(["[1]"] * len(names)), None)


@pytest.mark.asyncio
async def test_a_program_can_use_every_encoding() -> None:
    """Also one that a text names. Python imports each when it is first used, which is too late."""
    names = {module.name for module in pkgutil.iter_modules(encodings.__path__)} | {*aliases}
    given = ",".join(sorted(names | {"ISO-8859-7", "windows-1252", "x-unknown", "a.b", ""}))
    code = (
        "for name in result_1.split(','):\n    try:\n"
        "        print(name, 'a'.encode(name), repr(b'abcd'.decode(name)))\n"
        "    except (LookupError, UnicodeError) as error:\n        print(name, type(error), error)"
    )
    result = await RestrictedSandbox().run(code, 30.0, {"result_1": given})
    assert result.error is None
    assert result.output.splitlines() == _in_plain_python(f"result_1 = {given!r}\n{code}").splitlines()


@pytest.mark.asyncio
async def test_the_name_of_an_encoding_can_take_any_way() -> None:
    """Each of these is a program of its own, as the first one would load the others' encodings."""
    raw = "raw, word = bytes([0x80, 0xE9]), 'a' + chr(0x20AC)\n"
    programs = [
        raw + code
        for code in (
            "print(raw.decode(result_1))",
            "print(str(raw, result_1), bytes(word, encoding=result_1))",
            "make = str\nprint(make(raw, result_1))",
            "given = [raw, result_1]\nprint(str(*given))",
            "print(list(map(str, [raw], [result_1])))",
            "print(str.encode(word, result_1))",
            "import operator\nprint(operator.methodcaller('decode', result_1)(raw))",
            "print(raw.decode('windows 1252'))",
            "print(raw.decode('1252'))",
            "try:\n    raw.decode('x-' + result_1)\nexcept LookupError as error:\n    print(error)",
        )
    ]
    places = asyncio.Semaphore(6)

    async def run(code: str) -> str:
        async with places:
            result = await RestrictedSandbox().run(code, 30.0, {"result_1": "cp1252"})
        return result.output if result.success else f"FAILED {result.error}"

    outputs = await asyncio.gather(*(run(code) for code in programs))
    assert outputs == [_in_plain_python(f"result_1 = 'cp1252'\n{code}") for code in programs]


@pytest.mark.asyncio
async def test_long_output_arrives() -> None:
    """More than a pipe holds used to be reported as "timed out"."""
    result = await RestrictedSandbox().run("print('x' * 150_000)", timeout_seconds=20.0)
    assert (result.success, len(result.output), result.error) == (True, 150_000, None)


@pytest.mark.asyncio
async def test_output_and_errors_have_a_limit() -> None:
    codes = ["print('x' * 5_000_000)", "raise ValueError('x' * 5_000_000)"]
    printed, raised = await asyncio.gather(*(RestrictedSandbox().run(code, 20.0) for code in codes))
    assert (printed.success, len(printed.output)) == (True, MAX_OUTPUT_CHARS)
    assert (raised.success, len(raised.error or "")) == (False, MAX_OUTPUT_CHARS)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("code", "error"),
    [
        ("raise SystemExit(3)", "SystemExit: 3"),
        ("raise KeyboardInterrupt", "KeyboardInterrupt"),
        ("1 / 0", "ZeroDivisionError: division by zero"),
        ("def f():\n    return f()\nf()", "RecursionError"),
        ("def f(:", "SyntaxError"),
    ],
)
async def test_how_a_program_ends_is_reported(code: str, error: str) -> None:
    result = await RestrictedSandbox().run(code, timeout_seconds=20.0)
    assert result.success is False
    assert (result.error or "").startswith(error)
