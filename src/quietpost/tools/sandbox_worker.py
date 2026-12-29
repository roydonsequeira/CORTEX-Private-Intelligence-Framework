"""What runs in the process of the default sandbox. ``sandbox.py`` starts it.

The process is a bare Python: no site-packages, none of Quietpost's other modules, and of the
environment only what Python needs to start. It gets one program as a line of JSON on its
standard input and answers in the same way. Two things hold the program, and neither relies on
the other:

- What it can name. RestrictedPython compiles it, so each attribute it reads goes through
  ``_guarded_getattr``. An import gives it the public names of a module, never the module.
- What the process can do. ``_give_up_effects`` runs before the program starts and can't be
  taken back. From then on files, processes, sockets and imports are refused, whichever way
  the code got to them. ``open()`` asks Quietpost, which reads the workspace file.

This file imports only the standard library and RestrictedPython, because the process has
nothing else.
"""

import ast
import atexit
import base64
import builtins
import codecs
import collections
import contextlib
import encodings
import faulthandler
import functools
import gc
import importlib
import io
import json
import operator
import os
import pkgutil
import string
import sys
import time
import types
import typing
import warnings
from _string import (  # type: ignore[import-not-found]
    formatter_field_name_split,
    formatter_parser,
)
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from RestrictedPython import compile_restricted
from RestrictedPython.Eval import default_guarded_getitem
from RestrictedPython.Guards import (
    guarded_iter_unpack_sequence,
    guarded_unpack_sequence,
    safe_builtins,
)
from RestrictedPython.PrintCollector import PrintCollector
from RestrictedPython.transformer import INSPECT_ATTRIBUTES

# The standard library modules that a program may import. They compute, and need no files,
# network or other processes. ``dataclasses`` isn't one of them: RestrictedPython refuses its
# annotated fields, and it builds code out of the names of fields.
SAFE_MODULES = frozenset(
    {
        "math", "cmath", "statistics", "random", "decimal", "fractions",
        "json", "csv", "datetime", "itertools", "functools", "operator", "re",
        "string", "textwrap", "collections", "heapq", "bisect", "calendar",
        "uuid", "hashlib", "base64", "unicodedata", "typing", "enum", "time",
    }
)
_SUBMODULES = frozenset({"collections.abc", "json.decoder", "json.encoder"})
# A few functions of these modules import another one when they are first called. Nothing can
# be imported once the program runs, so these are loaded before. (The "idna" encoding uses
# punycode, and ``json.loads`` finds out by itself which of the UTF encodings bytes are in.)
_LOADED_FIRST = (
    "_sha2", "_strptime", "contextlib", "copy", "encodings.punycode", "encodings.utf_16_be",
    "encodings.utf_16_le", "encodings.utf_32_be", "encodings.utf_32_le", "encodings.utf_8_sig",
    "inspect", "warnings",
)

# Longer output and errors are cut. python_exec shows the model far less.
MAX_OUTPUT_CHARS = 200_000

Message = dict[str, Any]
ReadFile = Callable[[str], bytes]


# --- The process ------------------------------------------------------------------------


def main() -> None:
    """Run the one program that Quietpost sends, and answer with what it printed.

    Messages are lines of JSON. In: ``code``, ``texts``, ``files`` (whether there is a
    workspace) and ``seconds``. Out: ``started``, then any number of ``read`` with a path, each
    answered with ``data`` or an ``error``, and at last ``output`` or ``error``.
    """
    hear, say = _channel()
    given = hear()
    # Ends the process if nobody else does, for example because the server was killed.
    faulthandler.dump_traceback_later(given["seconds"], exit=True)
    _load_modules(given["code"])
    _give_up_effects()

    def read(path: str) -> bytes:
        say({"read": path})
        answer = hear()
        if "error" in answer:
            raise getattr(builtins, answer["error"], OSError)(answer["message"])
        return base64.b64decode(answer["data"])

    try:
        program = _compile(given["code"])
        say({"started": True})
        output = _run(program, given["texts"], read if given["files"] else None)
        answer = {"output": output[:MAX_OUTPUT_CHARS]}
    except BaseException as error:
        answer = {"error": _describe(error)[:MAX_OUTPUT_CHARS]}
    say(answer)
    os._exit(0)  # nothing of the program's runs after this, not even a "finally"


def _channel() -> tuple[Callable[[], Message], Callable[[Message], None]]:
    """How to hear a message from Quietpost, and how to say one."""
    lines_in, lines_out = sys.stdin.buffer, sys.stdout.buffer

    def hear() -> Message:
        message: Message = json.loads(lines_in.readline())
        return message

    def say(message: Message) -> None:
        lines_out.write(json.dumps(message).encode("ascii") + b"\n")
        lines_out.flush()

    return hear, say


def _describe(error: BaseException) -> str:
    kind = type(error).__name__
    try:
        return f"{kind}: {error}"
    except Exception:  # the message can hold an object of the program's own
        return kind


def _load_modules(code: str) -> None:
    """Load all that the program can need, as nothing can be loaded later on."""
    for name in _LOADED_FIRST:
        importlib.import_module(name)
    for name in SAFE_MODULES:
        _module(name)
    time.localtime()  # reads the time zone, which is a file on Linux
    with contextlib.suppress(SyntaxError, ValueError, RecursionError, MemoryError):
        _load_encodings(ast.parse(code))


def _load_encodings(program: ast.Module) -> None:
    """Load the encodings that a program can use, as Python imports one when it is first used.

    For most programs this finds "cp1252" in the code. Loading all of them takes 0.3 s on
    Windows, so that is for a program that can get the name from its data.
    """
    if _can_use_any_encoding(program):
        for module in pkgutil.iter_modules(encodings.__path__):
            if not module.name.endswith("_codec"):  # "bz2_codec" and the like aren't for text
                with contextlib.suppress(ImportError):  # "mbcs" exists on Windows alone
                    importlib.import_module(f"encodings.{module.name}")
        return
    for node in ast.walk(program):
        text = node.value if isinstance(node, ast.Constant) else None
        if isinstance(text, str) and len(text) < 30 and f"_{text}".replace("-", "_").isidentifier():
            with contextlib.suppress(Exception):
                codecs.lookup(text)


def _can_use_any_encoding(program: ast.Module) -> bool:
    """Whether an encoding can come from anywhere but the code, as in ``raw.decode(charset)``.

    It can't in ``raw.decode()`` and ``raw.decode("cp1252")``.
    """
    methods, called = {"encode", "decode"}, set()
    for node in ast.walk(program):  # comes to a call before it comes to its parts
        if isinstance(node, ast.Call):
            given = [word.value for word in node.keywords if word.arg in {"encoding", None}]
            if isinstance(node.func, ast.Attribute) and node.func.attr in methods:
                called.add(node.func)
                given += node.args[:1]
            elif isinstance(node.func, ast.Name) and node.func.id in {"str", "bytes"}:
                given += node.args[1:2]
            if not all(isinstance(name, ast.Constant) for name in given):
                return True
        elif isinstance(node, ast.Attribute) and node.attr in methods and node not in called:
            return True  # map(bytes.decode, ...)
        elif isinstance(node, ast.Constant) and node.value in methods:
            return True  # getattr(raw, "decode")
    return False


def _give_up_effects() -> None:
    """From here on the process can compute and talk to Quietpost, and nothing else.

    On Linux and macOS the kernel refuses first: this process may open no file or socket,
    and start no other process. The last of these doesn't hold for root, nor on Linux for a
    process with CAP_SYS_ADMIN or CAP_SYS_RESOURCE: the kernel lets them start as many as they
    like, and the Docker stacks run the server as root. Nor does the kernel refuse what needs no
    open file: a folder or a link can be made, and a file renamed, deleted or emptied by its
    name. So the audit hook, which no one can take out again, refuses all of these.

    A program without any guard on names could still get around a hook with what Python doesn't
    report to it, so that goes too. ``_imp`` sets up modules that are built into Python, and one
    of them starts interpreters that the hook doesn't see. Signal handlers and the garbage
    collector run a program's code at any moment, also inside the hook, whose variables that
    code can change since Python 3.13. And a Python that shuts down drops its hooks before it
    drops a program's last objects, so this process ends before that. ``mkfifo`` and ``mknod``
    aren't reported either.
    """
    gc.disable()
    atexit.register(os._exit, 1)
    if sys.platform != "win32":
        import resource

        for limit in ("RLIMIT_NOFILE", "RLIMIT_NPROC", "RLIMIT_FSIZE", "RLIMIT_CORE"):
            with contextlib.suppress(OSError, ValueError, AttributeError):
                resource.setrlimit(getattr(resource, limit), (0, 0))
    for name in ("_imp", "_signal", "atexit", "gc"):
        vars(sys.modules[name]).clear()
    for module in ("os", os.name):
        for name in ("mkfifo", "mknod"):
            vars(sys.modules[module]).pop(name, None)
    sys.addaudithook(_refuse_effects)


def _refuse_effects(event: str, args: tuple[Any, ...]) -> None:
    """Audit hook: refuse whatever Python reports, but for what computing needs.

    Python calls this for each file, process, socket, import and more, whichever way the code
    got there. The allowed events stand in the code and not in a variable, so that a program
    which got as far as this module's variables couldn't add one.
    """
    if event not in {
        "array.__new__",
        "builtins.id",
        "compile",
        "exec",
        "object.__delattr__",
        "object.__getattr__",
        "object.__setattr__",
        "sys._getframe",
        "sys._getframemodulename",
        "time.sleep",
    }:
        # Python takes an ImportError to mean that there is no such encoding, and says so.
        kind = ImportError if event == "import" else PermissionError
        raise kind(f"'{event}' is not permitted in the sandbox")
    if event == "object.__setattr__" and args[1] == "__code__":  # of this function, say
        raise PermissionError("changing a function's code is not permitted in the sandbox")


# --- Compiling and running --------------------------------------------------------------

_PROGRAM_NAME = "quietpost_sandbox"
_REPL_VALUE_NAME = "quietpost_repl_value"
# (variable name, value) of a trailing ``result = ...`` assignment.
_REPL_ASSIGNED_NAME = "quietpost_repl_assigned"
_NO_OUTPUT_MESSAGE = (
    "(code ran successfully but produced no output — use print() to show results)"
)


def run_code(
    code: str, texts: Mapping[str, str] | None = None, read: ReadFile | None = None
) -> str:
    """Compile a program and run it in this process, with the guards on names alone."""
    return _run(_compile(code), texts or {}, read)


def _compile(code: str) -> types.CodeType:
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", SyntaxWarning)
        try:
            program: types.CodeType = compile_restricted(
                _prepare(code), "<quietpost-python-exec>", "exec"
            )
        except SyntaxError as exc:
            # RestrictedPython packs its policy violations into a tuple of lines.
            detail = exc.args[0] if exc.args else exc
            if isinstance(detail, tuple):
                detail = "; ".join(str(item) for item in detail)
            raise SyntaxError(str(detail)) from None
    return program


def _run(program: types.CodeType, texts: Mapping[str, str], read: ReadFile | None) -> str:
    """Run a compiled program and return what it printed.

    ``texts`` are strings that the program can use by name. ``read`` gives it an ``open()``.

    A single namespace is used for globals and locals so that a top-level
    function definition is visible when the same snippet calls it (with separate
    dicts, ``def f(): ...`` then ``f()`` raises "name 'f' is not defined").

    Like a REPL, a bare expression on the last line (``fibonacci(20)``) has its
    value reported — LLM-written snippets routinely forget to ``print`` it. A
    snippet that prints nothing and ends in an assignment (``result = 2**100 // 3``)
    reports that variable, so the model never has to guess a value it did not see.
    """
    namespace = dict(texts) | _safe_globals(read)
    # One collector for every scope. RestrictedPython gives each function its
    # own by default and only the module's was read, so print() inside a
    # function or method was silently lost ("def main(): print(42)" printed
    # nothing, and the model was told to use print()).
    printed = PrintCollector(_guarded_getattr)  # type: ignore[no-untyped-call]
    namespace["_print_"] = lambda _getattr_=None: printed
    stdout = io.StringIO()
    with contextlib.redirect_stdout(stdout):
        exec(program, namespace)  # noqa: S102
    collected = printed()
    direct_stdout = stdout.getvalue()
    parts = [part for part in (direct_stdout, collected) if part]
    value = namespace.get(_REPL_VALUE_NAME)
    if value is not None:
        parts.append(value if isinstance(value, str) else repr(value))
    assigned = namespace.get(_REPL_ASSIGNED_NAME)
    if not parts and isinstance(assigned, tuple) and assigned[1] is not None:
        parts.append(f"{assigned[0]} = {assigned[1]!r}")
    output = "\n".join(parts).strip()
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


# --- What a program can name ------------------------------------------------------------


def _guarded_getattr(obj: object, name: str, *default: Any) -> Any:
    """Read an attribute for a program. Every way to read one leads through here.

    Names that start with an underscore lead from any object to Python's own machinery, and
    those of ``INSPECT_ATTRIBUTES`` from a generator or an error to the variables of the code
    around it. RestrictedPython refuses both where they stand in the code, and this refuses
    them in ``getattr(x, "gi_frame")``.
    """
    if type(name) is not str:  # a str of the program's own could deny how it starts
        raise TypeError("the name of an attribute must be a plain str in the sandbox")
    _refuse_hidden(name)
    value = getattr(obj, name, *default)
    if type(value) in _PLAIN_TYPES and name not in _GUARDED_METHODS:
        return value  # the usual case, so that a loop doesn't pay for the rest
    return _guarded_value(value, name)


def _refuse_hidden(name: str) -> None:
    if name[:1] == "_" or name in INSPECT_ATTRIBUTES:
        raise AttributeError(f"access to '{name}' is not permitted in the sandbox")


def _guarded_value(value: Any, name: str) -> Any:
    """``value``, or what a program gets instead of it."""
    if isinstance(value, types.ModuleType):
        raise AttributeError(f"access to module '{name}' is not permitted in the sandbox")
    function: Any = value
    bound_to: tuple[Any, ...] = ()
    if isinstance(value, types.MethodType):
        function, bound_to = value.__func__, (value.__self__,)
    elif isinstance(value, types.BuiltinMethodType) and isinstance(value.__self__, str):
        function, bound_to = getattr(str, value.__name__, None), (value.__self__,)
    if isinstance(function, _KINDS_OF_FUNCTION):
        # What makes classes takes any method for them, dunder methods too.
        makes_classes = isinstance(function, type) and issubclass(function, type)
        if makes_classes or function in _REFUSED:
            raise AttributeError(f"access to '{name}' is not permitted in the sandbox")
        if (guarded := _GUARDED_INSTEAD.get(function)) is not None:
            return functools.partial(guarded, *bound_to) if bound_to else guarded
    return value


def _guarded_hasattr(obj: object, name: str) -> bool:
    """``hasattr`` routed through the same guard as attribute reads."""
    try:
        _guarded_getattr(obj, name)
    except AttributeError:
        return False
    return True


def _guarded_attrgetter(*names: str) -> Callable[[object], Any]:
    """``operator.attrgetter`` that reads each attribute through the guard."""

    def get(obj: object) -> Any:
        found = tuple(functools.reduce(_guarded_getattr, name.split("."), obj) for name in names)
        return found[0] if len(found) == 1 else found

    return get


def _guarded_methodcaller(name: str, /, *args: Any, **kwargs: Any) -> Callable[[object], Any]:
    """``operator.methodcaller`` that finds the method through the guard."""
    return lambda obj: _guarded_getattr(obj, name)(*args, **kwargs)


def _guarded_update_wrapper(wrapper: Any, wrapped: Any) -> Any:
    """``functools.update_wrapper`` without the choice of which attributes it copies."""
    return functools.update_wrapper(wrapper, wrapped)


def _guarded_wraps(wrapped: Any) -> Callable[[Any], Any]:
    return lambda wrapper: functools.update_wrapper(wrapper, wrapped)


class _GuardedFormatter(string.Formatter):
    """Reads the attributes in ``"{0.name}"`` through the guard, as it can hand them out."""

    def get_field(self, field_name: str, args: Sequence[Any], kwargs: Mapping[str, Any]) -> Any:
        first, rest = formatter_field_name_split(field_name)
        value = self.get_value(first, args, kwargs)
        for is_attribute, key in rest:
            value = _guarded_getattr(value, key) if is_attribute else value[key]
        return value, first


def _guarded_format(text: str, /, *args: Any, **kwargs: Any) -> str:
    text = str.__str__(text)  # a plain str, also of a kind of str that the program made
    _check_format(text)
    return text.format(*args, **kwargs)


def _guarded_format_map(text: str, mapping: Mapping[str, Any], /) -> str:
    text = str.__str__(text)
    _check_format(text)
    return text.format_map(mapping)


@functools.lru_cache
def _check_format(text: str) -> None:
    """Refuse a format such as ``{0.__class__}``, which reads what the program itself can't.

    What is wrong with the text otherwise is for Python to say. It reads the text in the same
    order, so it stops at the same place.
    """
    with contextlib.suppress(ValueError):
        for _, field, spec, _ in formatter_parser(text):
            for is_attribute, name in formatter_field_name_split(field or "")[1]:
                if is_attribute:
                    _refuse_hidden(name)
            if spec:
                _check_format(spec)


class _TypeOfType(type):
    def __call__(cls, *args: Any) -> Any:
        if len(args) != 1:
            raise TypeError("type() makes no classes in the sandbox; use a class statement")
        kind = type(args[0])
        return _Type if issubclass(kind, type) else kind

    def __instancecheck__(cls, instance: object) -> bool:
        return isinstance(instance, type)

    def __subclasscheck__(cls, subclass: type) -> bool:
        return issubclass(subclass, type)

    def __repr__(cls) -> str:
        return repr(type)


class _Type(metaclass=_TypeOfType):
    """``type`` for a program: it says what something is.

    The real one also makes classes, with dunder methods that a class statement can't have
    here, and the standard library trusts what those methods say.
    """

    def __class_getitem__(cls, item: Any) -> Any:
        return typing.Type[item]  # noqa: UP006  (type[item](...) would call the real one)


# What needs no second look, unless it is a method with one of these names.
_PLAIN_TYPES = frozenset(
    {
        int, float, complex, bool, str, bytes, list, tuple, dict, set, frozenset, type(None),
        types.BuiltinMethodType, types.MethodType,
    }
)
_GUARDED_METHODS = frozenset({"format", "format_map", "evaluate"})
_KINDS_OF_FUNCTION = (types.FunctionType, types.MethodDescriptorType, type)
_GUARDED_INSTEAD: dict[Any, Callable[..., Any]] = {
    operator.attrgetter: _guarded_attrgetter,
    operator.methodcaller: _guarded_methodcaller,
    functools.update_wrapper: _guarded_update_wrapper,
    functools.wraps: _guarded_wraps,
    string.Formatter: _GuardedFormatter,
    str.format: _guarded_format,
    str.format_map: _guarded_format_map,
}
# These read attributes by name with no way to guard it, or run text as code.
_REFUSED = frozenset(
    {
        collections.UserString.format,
        collections.UserString.format_map,
        typing.ForwardRef,
        getattr(typing.ForwardRef, "evaluate", None),  # Python 3.14
    }
)
# Public names that a program doesn't get. Some run the text of a type hint as code or give
# out an object that does (typing, singledispatch), one returns the real getattr
# (pickle_by_enum_name), one writes into a module (global_enum), get_origin(Type[int]) is the
# real type, and tzset would look for the time zone's file.
_KEPT_BACK = {
    "enum": {"global_enum", "pickle_by_enum_name"},
    "functools": {"singledispatch", "singledispatchmethod"},
    "time": {"tzset"},
    "typing": {"ForwardRef", "evaluate_forward_ref", "get_args", "get_origin", "get_type_hints"},
}
# Names that programs use although the module's own list leaves them out.
_ALSO_PUBLIC = {"calendar": {"mdays"}, "hashlib": {"scrypt"}}


class _Module:
    """What a program gets for a module: its public names, and no other module it uses.

    From a real module it is two steps to all of Python: ``json.codecs.open``.
    """

    def __init__(self, name: str, names: dict[str, Any], kept_back: frozenset[str]) -> None:
        vars(self).update(names)
        self._name, self._kept_back = name, kept_back

    def __getattr__(self, name: str) -> Any:
        if name in self._kept_back:
            raise AttributeError(f"'{self._name}.{name}' is not permitted in the sandbox")
        raise AttributeError(f"module '{self._name}' has no attribute '{name}'")

    def __repr__(self) -> str:
        return f"<module '{self._name}'>"


@functools.cache
def _module(name: str) -> _Module:
    """The names of one module of ``SAFE_MODULES`` or ``_SUBMODULES``."""
    module = importlib.import_module(name)
    public = {item for item in dir(module) if not item.startswith("_")}
    listed = set(getattr(module, "__all__", public)) | _ALSO_PUBLIC.get(name, set())
    given: dict[str, Any] = {}
    for item in listed - _KEPT_BACK.get(name, set()):
        with contextlib.suppress(AttributeError):  # a module, or refused, or not in this Python
            given[item] = _guarded_value(getattr(module, item), item)
    for submodule in _SUBMODULES:
        parent, _, item = submodule.rpartition(".")
        if parent == name:
            given[item] = _module(submodule)
    return _Module(name, given, frozenset((public | listed) - given.keys()))


def _safe_import(
    name: str,
    _globals: Any = None,
    _locals: Any = None,
    fromlist: Sequence[str] | None = (),
    level: int = 0,
) -> Any:
    """``__import__`` for a program: only ``SAFE_MODULES``, and of those only the names.

    LLM-generated code routinely writes ``import math`` / ``import json``; without
    this, every such snippet fails with "__import__ not found".
    """
    if level != 0:
        raise ImportError("relative imports are not permitted in the sandbox")
    if name == "_strptime":  # imported from C by datetime.strptime, which takes it from sys.modules
        return None
    if name not in SAFE_MODULES | _SUBMODULES:
        raise ImportError(f"import of '{name}' is not permitted in the sandbox")
    if not fromlist:  # bare `import a.b` binds the top package `a`
        return _module(name.split(".")[0])
    module = _module(name)
    for item in fromlist:
        if not hasattr(module, item):
            raise ImportError(f"cannot import name '{item}' from '{name}' in the sandbox")
    return module


def _guarded_write(obj: Any) -> Any:
    """Write guard for ``obj.attr = v`` / ``obj[k] = v``.

    Each snippet runs in its own short-lived process, so mutating ordinary
    objects (lists, dicts, instances of snippet-defined classes) cannot affect
    Quietpost. Writes onto modules are still refused, and underscore attributes are
    already rejected at compile time by RestrictedPython.
    """
    if isinstance(obj, types.ModuleType | _Module):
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


def _apply(function: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
    """What RestrictedPython makes of ``f(*args, **kwargs)``. Other calls aren't guarded either."""
    return function(*args, **kwargs)


_READ_MODES = frozenset({"r", "rt", "tr", "rb", "br"})


def _opener(read: ReadFile) -> Callable[..., io.StringIO | io.BytesIO]:
    """Build the sandbox's ``open()``, which only reads, and only what ``read`` hands over.

    Seen live: asked to "read README.md, then use Python to count" a word, the
    model wrote ``with open('README.md') as f``; with no ``open`` the code failed
    and the model stated a count it never computed. The snippet gets an in-memory
    copy, never a real file handle. Extra arguments (encoding, newline, ...) are
    accepted and ignored.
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
        raw = read(file)
        if "b" in mode:
            return io.BytesIO(raw)
        # Text mode translates line endings, as open() does.
        text = raw.decode("utf-8", errors="replace")
        return io.StringIO(text.replace("\r\n", "\n").replace("\r", "\n"))

    return sandbox_open


def _safe_globals(read: ReadFile | None = None) -> dict[str, Any]:
    """Return the restricted globals dict used for all code execution.

    ``open`` exists only when there is a workspace, and only for reading.
    """
    names = dict(safe_builtins)
    if read is not None:
        names["open"] = _opener(read)
    names.update(
        {
            "__import__": _safe_import,
            "getattr": _guarded_getattr,
            "hasattr": _guarded_hasattr,
            "isinstance": isinstance,
            "issubclass": issubclass,
            "type": _Type,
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
        "__builtins__": names,
        "__metaclass__": type,
        "__name__": _PROGRAM_NAME,
        "_print_": PrintCollector,
        "_write_": _guarded_write,
        "_inplacevar_": _inplace_var,
        "_apply_": _apply,
        "_getattr_": _guarded_getattr,
        "_getitem_": default_guarded_getitem,
        "_getiter_": iter,
        "_iter_unpack_sequence_": guarded_iter_unpack_sequence,
        "_unpack_sequence_": guarded_unpack_sequence,
        "json": _module("json"),
        "math": _module("math"),
        "datetime": _module("datetime").datetime,
    }
