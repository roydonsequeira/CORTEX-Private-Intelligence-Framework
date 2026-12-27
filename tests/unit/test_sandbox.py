"""Unit tests for the pluggable code sandboxes."""

import ast
import subprocess
import sys
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest
import structlog

from quietpost.config.settings import Settings
from quietpost.tools.sandbox import (
    ContainerSandbox,
    RestrictedSandbox,
    create_sandbox,
)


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
    from quietpost.tools.sandbox import _run_code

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
    from quietpost.tools.sandbox import _run_code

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
    from quietpost.tools.sandbox import _run_code

    assert _run_code(code) == "42"


def test_other_uses_of_dunder_name_stay_refused() -> None:
    """Only the exact main guard is rewritten; __name__ itself is still off-limits."""
    from quietpost.tools.sandbox import _run_code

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
    from quietpost.tools.sandbox import _run_code

    assert _run_code(code) == expected


def test_augmented_item_assignment_evaluates_the_key_once() -> None:
    """Like Python, the container and key expressions run once, not twice."""
    from quietpost.tools.sandbox import _run_code

    code = (
        "calls = []\ndef key():\n    calls.append(1)\n    return 'k'\n"
        "d = {'k': 1}\nd[key()] += 1\nprint(d['k'], len(calls))"
    )
    assert _run_code(code) == "2 1"


def test_augmented_assignment_keeps_private_attributes_blocked() -> None:
    """The rewrite changes no policy: underscore attributes stay refused."""
    from quietpost.tools.sandbox import _run_code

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
    from quietpost.tools.sandbox import _run_code

    root = _workspace(tmp_path)
    (root / "notes.txt").write_text("keep me", encoding="utf-8")
    (root / ".env").write_text("SECRET=1", encoding="utf-8")
    (root / ".git").mkdir()
    (root / ".git" / "config").write_text("[core]", encoding="utf-8")
    (root / "data.bin").write_bytes(b"abc\x00def")
    (root / "big.txt").write_bytes(b"a" * 1_048_577)
    (tmp_path / "outside.txt").write_text("outside", encoding="utf-8")

    with pytest.raises((OSError, TypeError)) as exc_info:
        _run_code(code, str(root))
    assert error in str(exc_info.value)
    assert (root / "notes.txt").read_text(encoding="utf-8") == "keep me"


def test_workspace_open_refuses_absolute_paths_outside(tmp_path: Any) -> None:
    """An absolute path to a real file outside the workspace is denied."""
    from quietpost.tools.sandbox import _run_code

    root = _workspace(tmp_path)
    outside = tmp_path / "outside.txt"
    outside.write_text("outside", encoding="utf-8")
    with pytest.raises(OSError, match="Access denied"):
        _run_code(f"open({str(outside)!r}).read()", str(root))


def test_workspace_open_refuses_symlink_escape(tmp_path: Any) -> None:
    """A symlink inside the workspace that points outside it is denied."""
    from quietpost.tools.sandbox import _run_code

    root = _workspace(tmp_path)
    outside = tmp_path / "outside.txt"
    outside.write_text("outside", encoding="utf-8")
    try:
        (root / "link.txt").symlink_to(outside)
    except OSError:
        pytest.skip("creating symlinks is not permitted here")
    with pytest.raises(OSError, match="Access denied"):
        _run_code("open('link.txt').read()", str(root))


def test_workspace_open_reads_like_open(tmp_path: Any) -> None:
    """Text mode translates CRLF line endings; 'rb' returns bytes; lines iterate."""
    from quietpost.tools.sandbox import _run_code

    root = _workspace(tmp_path)
    (root / "data.csv").write_bytes(b"name,score\r\nada,3\r\nsam,4\r\n")
    assert _run_code("print(len(open('data.csv').readlines()))", str(root)) == "3"
    assert _run_code("print(open('data.csv', 'rb').read()[:4])", str(root)) == "b'name'"
    code = (
        "total = 0\n"
        "for line in open('data.csv', encoding='utf-8').readlines()[1:]:\n"
        "    total += int(line.strip().split(',')[1])\n"
        "print(total)"
    )
    assert _run_code(code, str(root)) == "7"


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
