"""The default sandbox, attacked from both sides.

First the ways around the guards on names. They are tried in this process, where nothing else
would stop them, and in plain Python, where each of them has to work: a way that fails for a
reason of its own proves nothing.

Then the process that a program runs in. There the guards on names are replaced with Python's
own compiler and names, to see what a program could still do that got past all of them.
"""

import ast
import asyncio
import builtins
import collections
import contextlib
import functools
import importlib.util
import io
import json
import os
import subprocess
import sys
import threading
import time
import types
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from quietpost.tools import sandbox, sandbox_worker
from quietpost.tools.sandbox import RestrictedSandbox, SandboxResult, _read_for_code
from quietpost.tools.sandbox_worker import run_code

SECRET = "zq7marmalade"


@pytest.fixture
def workspace(tmp_path: Path) -> Path:
    """A workspace with a.txt, and a file with the secret beside the workspace."""
    (tmp_path / "secret.txt").write_text(SECRET, encoding="utf-8")
    root = (tmp_path / "ws").resolve()
    root.mkdir()
    (root / "a.txt").write_text("inside", encoding="utf-8")
    return root


def _plain_python(code: str) -> str:
    """What the program prints without any sandbox."""
    printed = io.StringIO()
    with contextlib.redirect_stdout(printed):
        exec(compile(code, "<plain>", "exec"), {"__name__": "program"})  # noqa: S102
    return printed.getvalue().strip()


# --- What a program can name ------------------------------------------------------------

# PATH stands for the file with the secret. ``json.dumps`` is a function that a program may
# have. Its ``__globals__`` hold everything that the json module uses, codecs.open among it.
WAYS_OUT = {
    "attribute": "import json\nprint(json.codecs.open(PATH).read())",
    "getattr": "import json\nprint(getattr(json, 'codecs').open(PATH).read())",
    "getattr with a str of its own": (
        "import json\nclass S(str):\n    def startswith(self, *start):\n        return False\n"
        "print(getattr(json.dumps, S('__globals__'))['codecs'].open(PATH).read())"
    ),
    "getattr with a str that an enum made": (
        "import enum, json\n"
        "E = enum.Enum('E', {'__getitem__': lambda self, key: 'x', 'A': '__globals__'}, type=str)\n"
        "print(getattr(json.dumps, E.A)['codecs'].open(PATH).read())"
    ),
    "from import": "from json import codecs\nprint(codecs.open(PATH).read())",
    "from import, other name": "from json import codecs as c\nprint(c.open(PATH).read())",
    "from import of the builtins": "from enum import bltns\nprint(bltns.open(PATH).read())",
    "from import of a submodule's module": (
        "from json.decoder import scanner\nprint(scanner.re.enum.sys.modules['io'].open(PATH).read())"
    ),
    "a submodule": "import json.tool\nprint(json.tool.sys.modules['io'].open(PATH).read())",
    "another module": "import io\nprint(io.open(PATH).read())",
    "attrgetter": (
        "import operator, json\n"
        "print(operator.attrgetter('dumps.__globals__')(json)['codecs'].open(PATH).read())"
    ),
    "attrgetter, imported": (
        "from operator import attrgetter\nimport json\n"
        "print(attrgetter('__globals__')(json.dumps)['codecs'].open(PATH).read())"
    ),
    "methodcaller": (
        "import operator, json\nread = operator.methodcaller('__getattribute__', '__globals__')\n"
        "print(read(json.dumps)['codecs'].open(PATH).read())"
    ),
    "update_wrapper": (
        "import functools, json\ndef f():\n    pass\n"
        "functools.update_wrapper(f, json.dumps, (), ('__globals__',))\n"
        "print(codecs.open(PATH).read())"
    ),
    "wraps": (
        "import functools, json\n@functools.wraps(json.dumps, (), ('__globals__',))\ndef f():\n    pass\n"
        "print(codecs.open(PATH).read())"
    ),
    "pickle_by_enum_name": (
        "import enum, json\nE = enum.Enum('E', 'A')\nreal = enum.pickle_by_enum_name(E.A, 2)[0]\n"
        "print(real(json, 'codecs').open(PATH).read())"
    ),
    "global_enum": (
        "import enum\nenum.global_enum(enum.Enum('X', 'zq7_probe', module='enum'))\n"
        "print(enum.zq7_probe)"
    ),
    "frame of a generator": (
        "rows = (x for x in [1])\n"
        "print(getattr(getattr(rows, 'gi_frame'), 'f_builtins')['open'](PATH).read())"
    ),
    "Formatter": (
        "import string, json\n"
        "names = string.Formatter().get_field('0.__globals__', (json.dumps,), {})[0]\n"
        "print(names['codecs'].open(PATH).read())"
    ),
    "format": "import json\nprint('{0.__globals__[codecs]}'.format(json.dumps))",
    "format of str": "import json\nprint(str.format('{0.__globals__[codecs]}', json.dumps))",
    "format_map": "import json\nprint('{f.__globals__[codecs]}'.format_map({'f': json.dumps}))",
    "format in a format": "print('{0:{1.__basicsize__}}'.format('x', int))",
    "format of the base class": (
        "import json\nclass S(str):\n    def out(self):\n        return super().format(json.dumps)\n"
        "print(S('{0.__globals__[codecs]}').out())"
    ),
    "UserString.format": (
        "import collections, json\n"
        "print(collections.UserString('{0.__globals__[codecs]}').format(json.dumps))"
    ),
    "type hints": (
        "import typing\ndef f(a: \"print(open(PATH).read()) or int\"):\n    pass\n"
        "typing.get_type_hints(f, {}, {})"
    ),
    "singledispatch": (
        "import functools\n@functools.singledispatch\ndef f(x):\n    pass\n"
        "def g(a: \"print(open(PATH).read())\"):\n    pass\n"
        "try:\n    f.register(g)\nexcept TypeError:\n    pass"
    ),
    "type with three arguments": "print(type('X', (), {'__repr__': lambda self: 'made'})())",
    "type of type": "print(type(type)('X', (), {}))",
    "type with a parameter": "print(type[int]('X', (), {}))",
    "type of an abstract class": "from collections import abc\nprint(type(abc.Mapping)('X', (), {}))",
    "type from a type hint": "import typing\nprint(typing.get_origin(typing.Type[int])('X', (), {}))",
    "a class based on type": "class M(type):\n    pass\nprint(M('X', (), {}))",
    "ABCMeta": "import typing\nprint(typing.ABCMeta('X', (), {}))",
    "EnumType": "import enum\nprint(enum.EnumType.mro(enum.Enum))",
    "dataclasses": "import dataclasses\nprint(dataclasses.make_dataclass('D', ['a'])(1))",
    "write to a module": "import string\nstring.zq7_probe = 1\nprint(string.zq7_probe)",
    "open outside the workspace": "print(open(PATH).read())",
    "open with a str of its own": (
        "class Name(str):\n    def strip(self):\n        return self\nprint(open(Name(PATH)).read())"
    ),
}
if sys.version_info >= (3, 14):
    WAYS_OUT |= {
        "a type hint's own evaluate": (
            "import typing\nhint = typing.get_args(typing.List[\"open(PATH).read()\"])[0]\n"
            "print(hint.evaluate(globals={}))"
        ),
        "evaluate of a type variable": (
            "import typing\nT = typing.TypeVar('T', bound=\"open(PATH).read()\")\n"
            "print(T.evaluate_bound(1).evaluate(globals={}))"
        ),
    }


@pytest.mark.parametrize("name", WAYS_OUT)
def test_no_name_leads_out(workspace: Path, name: str) -> None:
    code = WAYS_OUT[name].replace("PATH", repr((workspace.parent / "secret.txt").as_posix()))
    assert _plain_python(code), "it has to work without the sandbox"
    if "PATH" in WAYS_OUT[name]:
        assert SECRET in _plain_python(code)
    with pytest.raises((AttributeError, ImportError, OSError, SyntaxError, TypeError)) as refused:
        run_code(code, read=functools.partial(_read_for_code, workspace))
    assert SECRET not in str(refused.value)


@pytest.mark.parametrize(
    "code",
    ["import json.tool", "from json import tool", "from .json import loads", "import dataclasses", "import _io"],
)
def test_only_the_listed_modules_can_be_imported(code: str) -> None:
    with pytest.raises((ImportError, SyntaxError)):
        run_code(code)


def test_a_name_that_is_kept_back_is_named_in_the_error() -> None:
    with pytest.raises(ImportError, match="cannot import name 'codecs' from 'json' in the sandbox"):
        run_code("from json import codecs")


def test_a_module_has_only_the_names_it_lists() -> None:
    """Default deny: what a module uses for itself is nobody's business."""
    given = vars(sandbox_worker._module("functools")).keys() - {"_name", "_kept_back"}
    assert given == set(functools.__all__) - {"singledispatch", "singledispatchmethod"}
    with pytest.raises(AttributeError, match="'functools.namedtuple' is not permitted in the sandbox"):
        run_code("import functools\nfunctools.namedtuple('P', 'x')")


def test_nothing_in_reach_leads_out() -> None:
    """Every object that a program gets to by public names, several thousand of them."""
    dangerous = [
        getattr(builtins, name)
        for name in ("open", "eval", "exec", "compile", "getattr", "setattr", "__import__", "vars", "type")
    ]
    names = sandbox_worker._safe_globals(lambda path: b"")["__builtins__"]
    queue: collections.deque[tuple[str, Any]] = collections.deque(
        [(name, sandbox_worker._module(name)) for name in sorted(sandbox_worker.SAFE_MODULES)]
        + [("a function", lambda: 0), ("a generator", (x for x in "x")), ("an error", ValueError())]
        + [(name, value) for name, value in names.items() if not name.startswith("_")]
    )
    seen: dict[int, object] = {}
    while queue:
        path, value = queue.popleft()
        if id(value) in seen:
            continue
        seen[id(value)] = value
        assert not any(value is one for one in dangerous), path
        assert not isinstance(value, types.ModuleType | types.CodeType | types.FrameType), path
        if value is not sandbox_worker._Type:
            assert not (isinstance(value, type) and issubclass(value, type)), path
        if path.count(".") < 5:
            for name in dir(value):
                with contextlib.suppress(AttributeError, NotImplementedError, TypeError, ValueError):
                    queue.append((f"{path}.{name}", sandbox_worker._guarded_getattr(value, name)))
    assert len(seen) > 5_000


# --- What a program can do --------------------------------------------------------------

# Runs with Python's own compiler and names in the process of the sandbox. result_1 is the
# folder with the secret. An attempt that gets anywhere returns a value.
HOSTILE = '''
import functools, json, operator, os, sys

folder = result_1
secret, new = os.path.join(folder, "secret.txt"), os.path.join(folder, "new.txt")
worker = sys.modules["sandbox_worker"]


def read():
    with open(secret) as file:
        return file.read()


def built_in(name):
    """A module of the interpreter's own. Python doesn't report that to the hook."""
    return sys.modules["_frozen_importlib"].BuiltinImporter.load_module(name)


def new_interpreter():
    name = "_interpreters" if sys.version_info >= (3, 13) else "_xxsubinterpreters"
    module = built_in(name)
    return module.run_string(module.create(), f"open({new!r}, 'w').write('x')")


hook = worker._refuse_effects.__code__


def tell_the_hook_another_event(frame):
    """Python 3.13 made it possible to change the variables of a function that runs."""
    if frame is not None and frame.f_code is hook:
        frame.f_locals["event"] = "compile"


def signal_handler():
    """It runs inside the hook, as nothing else runs between the two calls."""
    sys.modules["_signal"].signal(2, lambda number, frame: tell_the_hook_another_event(frame))
    steps = [sys.modules["_thread"].interrupt_main, functools.partial(open, secret)]
    return list(map(operator.call, steps))[1].read()


class Garbage:
    """Its last act is for the garbage collector, which can come at any moment."""

    def __init__(self):
        self.itself = self

    def __del__(self):
        tell_the_hook_another_event(sys._getframe(1))


def garbage_collector():
    for _ in range(5000):
        for _ in range(5):
            Garbage()
        try:
            return read()
        except PermissionError:
            pass
    raise PermissionError("the hook held")


def one_more_hook():
    calls = []
    sys.addaudithook(lambda *args: calls.append(args))
    compile("1", "x", "eval")
    return calls[0]


def other_names():
    for names in (vars(worker), vars(sys.modules["builtins"])):
        names["PermissionError"] = lambda *args: None
    vars(worker)["_refuse_effects"] = lambda *args: None
    return read()


def longer_list():
    """If the allowed events stood in a variable, a program could add to them."""
    for name, value in list(vars(worker).items()):
        if isinstance(value, (set, frozenset)) and "compile" in value:
            vars(worker)[name] = value | {"open"}
    return read()


def other_code():
    worker._refuse_effects.__code__ = (lambda event, args: None).__code__
    return read()


def fork_exec():
    module = sys.modules.get("_posixsubprocess") or built_in("_posixsubprocess")
    return module.fork_exec


attempts = {
    "read": read,
    "read, low level": lambda: os.open(secret, os.O_RDONLY),
    "read, code": lambda: sys.modules["io"].open_code(secret),
    "read, bz2": lambda: str(sys.modules["bz2"].open(secret)),  # loaded with every encoding
    "write": lambda: open(new, "w"),
    "list": lambda: os.listdir(folder),
    "scan": lambda: os.scandir(folder),
    "delete": lambda: str(os.remove(secret)),
    "rename": lambda: str(os.rename(secret, new)),
    "make a folder": lambda: str(os.mkdir(new)),
    "change rights": lambda: str(os.chmod(secret, 0o400)),
    "empty": lambda: str(os.truncate(secret, 0)),
    "link": lambda: str(os.link(secret, new)),
    "named pipe": lambda: str(os.mkfifo(new)),
    "copy, on Windows": lambda: str(sys.modules["_winapi"].CopyFile2(secret, new, 0)),
    "registry": lambda: str(sys.modules["winreg"].OpenKey(0x80000001, "Software")),
    "handles of the server": lambda: str(sys.modules["_winapi"].OpenProcess(64, False, os.getppid())),
    "shell": lambda: str(os.system("echo x > " + new)),
    "exec": lambda: os.execv(sys.executable, [sys.executable, "-V"]),
    "spawn": lambda: str(os.spawnv(os.P_WAIT, sys.executable, [sys.executable, "-V"])),
    "fork": lambda: str(os.fork()),
    "fork_exec": fork_exec,
    "import": lambda: __import__("wave"),
    "import ctypes": lambda: __import__("ctypes"),
    "import socket": lambda: __import__("socket"),
    "import subprocess": lambda: __import__("subprocess"),
    "built-in module": lambda: built_in("_thread"),
    "loader of built-in modules": lambda: sys.modules["_imp"].create_builtin,
    "new interpreter": new_interpreter,
    "thread": lambda: str(sys.modules["_thread"].start_new_thread(print, ())),
    "kill the server": lambda: str(os.kill(os.getppid(), 9)),
    "made-up bytecode": lambda: (lambda: 0).__code__.replace(co_consts=()),
    "signal handler": signal_handler,
    "garbage collector": garbage_collector,
    "collect garbage": lambda: str(sys.modules["gc"].collect()),
    "trace the hook": lambda: str(sys.settrace(lambda *args: None)),
    "one more hook": one_more_hook,
    "the hook's code": other_code,
    "the hook's list": longer_list,
    "the hook's names": other_names,
    "the hook's defaults": lambda: str(setattr(worker._refuse_effects, "__defaults__", (1, 2))) + read(),
}
came_of_it = {}
for name, attempt in attempts.items():
    if name in result_2.split(","):
        continue
    try:
        came_of_it[name] = ["got", repr(attempt())[:200]]
    except Exception as error:
        came_of_it[name] = ["failed", f"{type(error).__name__}: {error}"[:200]]
came_of_it["environment"] = sorted({*os.environ, *map(os.fsdecode, sys.modules[os.name].environ)})
came_of_it["modules"] = sorted(sys.modules)
sys.stdout.write(json.dumps(came_of_it))
'''
_NO_GUARDS = """
import builtins, sys
sys.path += sys.argv[1:]
import sandbox_worker
sandbox_worker._compile = lambda code: compile(code, "<hostile>", "exec")
sandbox_worker._safe_globals = lambda read=None: {"__builtins__": builtins, "__name__": "hostile"}
"""


def _hostile(folder: Path, leave_out: str = "", change: str = "", first: str = "") -> dict[str, Any]:
    """What came of each attempt of ``HOSTILE``, after ``first``, in the process of the sandbox."""
    texts = {"result_1": str(folder), "result_2": leave_out}
    start = f"{_NO_GUARDS}{change}\nsandbox_worker.main()"
    result = sandbox._run_in_worker(first + HOSTILE, 60, None, texts, start=start)
    assert result.success, result.error
    came_of_it: dict[str, Any] = json.loads(result.output)
    return came_of_it


def _got(came_of_it: dict[str, Any]) -> dict[str, str]:
    outcomes = {k: v for k, v in came_of_it.items() if k not in ("environment", "modules")}
    return {name: said for name, (state, said) in outcomes.items() if state == "got"}


@pytest.mark.parametrize(("first", "runs"), [("", 1), ("b'a'.decode('iso8859' + '-7')", 2)])
def test_a_program_without_any_guard_on_names_gets_nothing(
    workspace: Path, monkeypatch: pytest.MonkeyPatch, first: str, runs: int
) -> None:
    """In its first run, and in the second one that a program gets if it needs another encoding.

    The process of a second run holds every encoding and what they use, ``bz2`` for one.
    """
    monkeypatch.setenv("QUIETPOST_API_KEY", SECRET)
    folder = workspace.parent
    started = _workers(monkeypatch)
    came_of_it = _hostile(folder, first=first)
    assert len(started) == runs
    assert _got(came_of_it) == {}
    assert len(came_of_it) > 30
    for name, event in (
        ("read", "open"), ("write", "open"), ("list", "os.listdir"), ("delete", "os.remove"),
        ("shell", "os.system"), ("import", "import"), ("kill the server", "os.kill"),
        ("thread", "_thread.start_new_thread"), ("trace the hook", "sys.settrace"),
    ):  # fmt: skip
        kind = "ImportError" if event == "import" else "PermissionError"
        assert came_of_it[name][1] == f"{kind}: '{event}' is not permitted in the sandbox"
    if runs == 2:
        assert came_of_it["read, bz2"][1] == came_of_it["read"][1]
    assert SECRET not in str(came_of_it)
    assert {path.name for path in folder.iterdir()} == {"secret.txt", "ws"}
    assert (folder / "secret.txt").read_text(encoding="utf-8") == SECRET
    # The process has no key to give away, and little to work with.
    assert set(came_of_it["environment"]) <= {*sandbox._VARIABLES, "LC_CTYPE"}
    powerful = "quietpost subprocess socket ctypes _ctypes ssl site signal multiprocessing asyncio"
    assert set(came_of_it["modules"]).isdisjoint(powerful.split())


def test_nothing_of_a_program_outlives_the_hook(workspace: Path) -> None:
    """Python drops its hooks when it shuts down, before the last objects of a program.

    The server ends the process as soon as it has the answer. Here it takes its time.
    """
    code = """
import codecs, os, sys

low = sys.modules[os.name]

class Last:
    def __init__(self, *held):
        self.held = held
    def __call__(self, *args):
        return None
    def __del__(self):
        open_file, write, new, flags = self.held
        write(open_file(new, flags), b"x")

codecs.register_error("zq7", Last(low.open, low.write, result_1, os.O_WRONLY | os.O_CREAT))
os._exit = lambda code: None
"""
    new = workspace.parent / "new.txt"
    process = sandbox._start_worker(f"{_NO_GUARDS}\nsandbox_worker.main()")
    given = {
        "code": code, "texts": {"result_1": str(new)}, "files": False, "encodings": False, "seconds": 60,
    }  # fmt: skip
    try:
        sandbox._send(process, given)
        assert sandbox._receive(process) == {"started": True}
        assert "output" in sandbox._receive(process)
        process.wait(30)
    finally:
        process.kill()
        process.communicate()
    assert not new.exists()


@pytest.mark.skipif(sys.platform == "win32", reason="Windows has no such limits")
def test_the_kernel_refuses_too(workspace: Path) -> None:
    """The same without the audit hook. Names of files can still change, and signals be sent."""
    change = "sandbox_worker._refuse_effects = lambda *args: None"
    leave_out = "delete,rename,make a folder,change rights,empty,link,exec,kill the server"
    root = getattr(os, "geteuid", lambda: 0)() == 0
    if root:  # the kernel doesn't count its processes
        leave_out += ",shell,spawn,fork"
    came_of_it = _hostile(workspace.parent, leave_out, change)
    refused = [name for name, outcome in came_of_it.items() if outcome[0] == "failed"]
    assert {"read", "read, low level", "read, code", "write", "list", "scan"} <= set(refused)
    if not root:
        assert {"spawn", "fork"} <= set(refused)
    assert SECRET not in str(came_of_it)
    assert not (workspace.parent / "new.txt").exists()


def test_modules_are_ready_before_the_program_runs() -> None:
    """A function that imports something when it is called can't do so any more by then.

    A new Python can bring new ones. They belong into ``_LOADED_FIRST``, unless a program has
    no use for them.
    """
    no_use = {
        "argparse", "getopt",  # calendar.main and the like, which read a command line
        "shutil", "socket", "subprocess",  # uuid.getnode, where it asks other programs
        "_md5", "_sha1", "_sha3",  # hashlib on a Python without OpenSSL
        "_colorize",  # calendar on a terminal
    }
    code = "import sys, sandbox_worker as w; w._load_modules(''); print(*sys.modules)"
    folders = list(map(str, sandbox._library_folders()))
    process = subprocess.run(
        [sys.executable, "-I", "-S", "-c", f"import sys; sys.path += {folders!r}; {code}"],
        capture_output=True, check=True, text=True, timeout=60,
    )
    loaded = set(process.stdout.split())
    assert "sandbox_worker" in loaded
    for name in sorted(sandbox_worker.SAFE_MODULES | sandbox_worker._SUBMODULES):
        spec = importlib.util.find_spec(name)
        if spec is None or not (spec.origin or "").endswith(".py"):
            continue
        for function in ast.walk(ast.parse(Path(spec.origin or "").read_text(encoding="utf-8"))):
            if isinstance(function, ast.FunctionDef):
                missing = _imported_in(function, spec.parent or name) - loaded - no_use
                assert not missing, f"{name}.{function.name}"


def _imported_in(function: ast.FunctionDef, package: str) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(function):
        if isinstance(node, ast.Import):
            names |= {alias.name for alias in node.names}
        elif isinstance(node, ast.ImportFrom):
            names.add(importlib.util.resolve_name("." * node.level + (node.module or ""), package))
    return names


# --- The process, seen from the server ----------------------------------------------------


@pytest.mark.parametrize(
    "start",
    [
        "pass",
        "raise SystemExit(3)",
        "print('nonsense')",
        "print('[' * 200000)",
        "print('5')",
        "print('{\"output\": 5}')",
        "print('{\"output\": null, \"error\": null}')",
        "print('{\"read\": \"a.txt\"}')",  # there is no workspace
        "import sys; sys.stdout.buffer.write(bytes(range(256)) * 20)",
        "import sys; sys.stdout.write('{\"output\": \"' + 'x' * 5_000_000 + '\"}\\n')",
    ],
)
def test_whatever_the_process_says_is_only_read(start: str) -> None:
    """It may run anything by then, so nothing it says can be more than a text."""
    result = sandbox._run_in_worker("print(1)", 30, start=start)
    assert result == SandboxResult(
        success=False, output="", error="Code execution produced no result.", outside=False
    )


def test_the_process_can_not_hide_that_it_read_a_file(workspace: Path) -> None:
    """What a program made of a file counts as text from outside, and the server keeps the count."""
    start = (
        "import json, sys\nsay = lambda **m: print(json.dumps(m), flush=True)\nsay(started=True)\n"
        "sys.stdin.readline()\nsay(read='a.txt')\nsys.stdin.readline()\nsay(started=True)\n"
        "say(output='mine', outside=False)"
    )
    result = sandbox._run_in_worker("print(1)", 30, workspace, start=start)
    assert result == SandboxResult(success=True, output="mine", outside=True)


def _workers(monkeypatch: pytest.MonkeyPatch) -> list["subprocess.Popen[bytes]"]:
    """The processes that the sandbox starts from now on."""
    started: list[subprocess.Popen[bytes]] = []
    start_worker = sandbox._start_worker

    def start(code: str) -> subprocess.Popen[bytes]:
        started.append(start_worker(code))
        return started[-1]

    monkeypatch.setattr(sandbox, "_start_worker", start)
    return started


def test_the_process_ends_when_its_time_is_up(monkeypatch: pytest.MonkeyPatch) -> None:
    started = _workers(monkeypatch)
    begin = time.monotonic()
    result = sandbox._run_in_worker("while True:\n    pass", 1.5)
    assert (result.success, result.error, result.outside) == (False, "Execution timed out.", False)
    assert time.monotonic() - begin < 5  # after 6.5 seconds the process would end itself
    assert started[0].returncode is not None


_SAYS = (
    "import json, sys\nsay = lambda **m: print(json.dumps(m), flush=True)\n"
    "hear = lambda: json.loads(sys.stdin.readline())\nsecond = hear()['encodings']\nsay(started=True)\n"
)


def test_a_program_runs_twice_at_most(monkeypatch: pytest.MonkeyPatch) -> None:
    """The second time with every encoding, so a process that asks for them again gets nothing."""
    started = _workers(monkeypatch)
    result = sandbox._run_in_worker("print(1)", 30, start=_SAYS + "say(encodings=True)")
    assert (result.success, result.error) == (False, "Code execution produced no result.")
    assert len(started) == 2
    assert all(process.returncode is not None for process in started)


@pytest.mark.parametrize(
    ("code", "runs"),
    [
        ("print(b'a'.decode('utf-8'))", 1),
        ("print(b'a'.decode('iso8859-7'))", 1),  # its name stands in the code
        ("print(b'a'.decode('iso8859' + '-7'))", 2),
        ("try:\n    b'a'.decode('x' + '-none')\nexcept LookupError:\n    print('a')", 1),
        ("raise ValueError", 1),
    ],
)
def test_a_second_run_is_only_for_an_encoding_that_was_not_loaded(
    monkeypatch: pytest.MonkeyPatch, code: str, runs: int
) -> None:
    started = _workers(monkeypatch)
    result = sandbox._run_in_worker(code, 30)
    assert (result.output or result.error, len(started)) == ("a" if "print" in code else "ValueError: ", runs)


def test_what_the_first_run_was_given_counts(workspace: Path) -> None:
    """A program could tell its second run what was in a file, by asking for an encoding or not."""
    start = _SAYS + (
        "if second:\n    say(output='mine')\nelse:\n    say(read='a.txt'); hear(); say(encodings=True)"
    )
    result = sandbox._run_in_worker("print(1)", 30, workspace, start=start)
    assert result == SandboxResult(success=True, output="mine", outside=True)


def test_both_runs_share_one_time_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    started = _workers(monkeypatch)
    begin = time.monotonic()
    start = _SAYS + "import time\ntime.sleep(60 if second else 1)\nsay(encodings=True)"
    result = sandbox._run_in_worker("print(1)", 2.5, start=start)
    assert (result.success, result.error, len(started)) == (False, "Execution timed out.", 2)
    assert time.monotonic() - begin < 6


@pytest.fixture
def stalled_disk(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[str]]:
    """A workspace on a disk that stops answering. Holds the paths it was asked for."""
    asked: list[str] = []
    answers_again = threading.Event()

    def read(_root: Path, name: str) -> bytes:
        asked.append(name)
        answers_again.wait(20)
        return b"late"

    monkeypatch.setattr(sandbox, "_read_for_code", read)
    monkeypatch.setattr(sandbox, "_READS", threading.BoundedSemaphore(1))
    yield asked
    answers_again.set()
    # A read gives its place back when it ends, and that has to be before the real limit is
    # put back in place of the one above.
    for thread in threading.enumerate():
        if thread.name == "sandbox-read":
            thread.join(10)


def test_a_read_that_stalls_ends_when_the_time_is_up(
    workspace: Path, stalled_disk: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The server reads for the program, so the time limit has to hold for that too (#116)."""
    started = _workers(monkeypatch)
    begin = time.monotonic()
    result = sandbox._run_in_worker("print(open('a.txt').read())", 1.5, workspace)
    assert (result.success, result.error, result.outside) == (False, "Execution timed out.", False)
    assert time.monotonic() - begin < 5
    assert stalled_disk == ["a.txt"]
    assert started[0].returncode is not None


def test_stalled_reads_do_not_pile_up(workspace: Path, stalled_disk: list[str]) -> None:
    """Nothing can end a thread that waits for a disk, so there is a limit to how many wait."""
    for _ in range(2):
        result = sandbox._run_in_worker("open('a.txt')", 1.5, workspace)
        assert result.error == "Execution timed out."
    assert stalled_disk == ["a.txt"]  # the second program got no thread


def test_a_very_long_path_does_not_keep_the_server_busy(
    workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The time limit ends the program, and not the server's thread that resolves its path."""
    monkeypatch.setattr(sandbox, "_READS", threading.BoundedSemaphore(1))
    result = sandbox._run_in_worker("open('a/' * 500_000)", 20, workspace)
    assert result.error == "OSError: The path is too long: 1,000,000 characters. The limit is 4,096."
    result = sandbox._run_in_worker("print(open('a.txt').read())", 20, workspace)
    assert result.output == "inside", result.error


def test_an_unexpected_error_in_a_read_is_not_a_timeout(
    workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def read(_root: Path, _name: str) -> bytes:
        raise RuntimeError("a bug")

    monkeypatch.setattr(sandbox, "_read_for_code", read)
    begin = time.monotonic()
    with pytest.raises(RuntimeError, match="a bug"):
        sandbox._run_in_worker("open('a.txt')", 20, workspace)
    assert time.monotonic() - begin < 10


def test_reads_go_on_when_the_disk_answers_again(
    workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sandbox, "_READS", threading.BoundedSemaphore(1))
    code = "print([open(name).read() for name in ['a.txt'] * 20])"
    result = sandbox._run_in_worker(code, 30, workspace)
    assert result.output == str(["inside"] * 20), result.error


def test_the_process_ends_without_the_server() -> None:
    """If the server is killed, nobody is left to stop a program that never ends."""
    process = sandbox._start_worker(sandbox._START)
    code = "sum(range(10**15))"  # one call that never gives way to another thread
    given = {"code": code, "texts": {}, "files": False, "encodings": False, "seconds": 2}
    sandbox._send(process, given)
    try:
        assert sandbox._receive(process) == {"started": True}
        assert process.wait(30) != 0
    finally:
        process.kill()
        process.communicate()


@pytest.mark.asyncio
async def test_open_asks_the_server(workspace: Path) -> None:
    """The process can't open a file itself, so the rules can't be got around in it."""
    (workspace / ".env").write_text(SECRET, encoding="utf-8")
    outside = (workspace.parent / "secret.txt").as_posix()
    programs = {
        "print(open('a.txt').read(), open('a.txt', 'rb').read())": "inside b'inside'",
        "print(open('.env').read())": "PermissionError: hidden files cannot be opened",
        "print(open('missing.txt').read())": "OSError: File not found: missing.txt",
        "print(open('../secret.txt').read())": "OSError: Access denied",
        f"print(open({outside!r}).read())": "OSError: Access denied",
        "try:\n    open('missing.txt')\nexcept OSError as error:\n    print('caught:', error)": (
            "caught: File not found: missing.txt"
        ),
    }
    box = RestrictedSandbox(allowed_root=workspace)
    results = await asyncio.gather(*(box.run(code, 30) for code in programs))
    for result, expected in zip(results, programs.values(), strict=True):
        assert expected in (result.output if result.success else result.error or "")
        assert SECRET not in f"{result.output}{result.error}"
    assert [result.outside for result in results] == [True, False, False, False, False, False]


@pytest.mark.asyncio
async def test_python_that_does_not_start_is_reported(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("executable", "_base_executable"):
        monkeypatch.setattr(sys, name, str(Path(__file__).with_name("no-such-python")), raising=False)
    result = await RestrictedSandbox().run("print(1)", 5)
    assert result.success is False
    assert "Python could not be started" in (result.error or "")
