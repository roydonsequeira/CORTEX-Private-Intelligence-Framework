"""Showing an email in a terminal, and reading single key presses.

A terminal acts on the control characters in what it prints: they can move the cursor
over other text, change the window's title, and on some terminals type an answer back
as if the user had. Whoever sends an email chooses its characters, so everything from
one goes through `printable` first.
"""

from __future__ import annotations

import os
import re
import shutil
import sys
import time
import unicodedata
from collections import deque
from collections.abc import Iterator
from contextlib import contextmanager

# Joiners that Indian scripts and emoji need. They do nothing to a terminal.
_JOINERS = "\N{ZERO WIDTH NON-JOINER}\N{ZERO WIDTH JOINER}"
_SEPARATORS = "\t\N{LINE SEPARATOR}\N{PARAGRAPH SEPARATOR}"
# The separate screen that full-screen programs use. Leaving it brings back what was there
# before, and nothing shown on it can be scrolled back to.
_ENTER, _LEAVE = "\x1b[?1049h", "\x1b[?1049l"
_CLEAR = "\x1b[H\x1b[2J"
_ARROW_OR_FUNCTION_KEY = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|O.|.)?")
_POLL_SECONDS = 0.02
MAX_WIDTH = 100


def printable(text: str) -> str:
    """`text` as one line, without a character that a terminal or a reader's eye would
    take for something else: controls, direction marks, and invisible ones."""
    return "".join(
        " " if ch in _SEPARATORS else ch
        for ch in text
        if ch in _JOINERS or ch in _SEPARATORS or unicodedata.category(ch)[0] != "C"
    )


def columns(ch: str) -> int:
    """How many columns of the terminal a printable character takes."""
    if ch in _JOINERS or unicodedata.category(ch) in ("Mn", "Me"):
        return 0
    return 2 if unicodedata.east_asian_width(ch) in "WF" else 1


def fitted(text: str, width: int) -> str:
    """The start of `text` that fits on one line."""
    used = 0
    text = printable(text)
    for index, ch in enumerate(text):
        used += columns(ch)
        if used > width:
            return text[:index]
    return text


def wrapped(text: str, width: int) -> list[str]:
    """`text` as lines of a terminal, with its own line breaks kept."""
    lines: list[str] = []
    for line in text.splitlines():
        rest = printable(line).rstrip()
        while len(part := fitted(rest, width)) < len(rest):
            # Break at the last space that fits, or inside a word longer than the line.
            space = part.rfind(" ") if rest[len(part)] != " " else len(part)
            end = space if part[:space].strip() and space > 0 else max(1, len(part))
            lines.append(rest[:end].rstrip())
            rest = rest[end:].lstrip(" ")
        lines.append(rest)
    return lines


def has_keyboard() -> bool:
    """Whether somebody can type into this program.

    isatty isn't enough on Windows: it is also true for NUL, the empty input that a
    scheduled task gets, and asking for a password there waits for ever.
    """
    if sys.stdin is None or sys.stdin.closed or not sys.stdin.isatty():
        return False
    if sys.platform == "win32":
        import ctypes
        import msvcrt
        from ctypes import wintypes

        try:
            handle = wintypes.HANDLE(msvcrt.get_osfhandle(sys.stdin.fileno()))
        except OSError:
            return False  # something in Python that stands in for the input
        return bool(ctypes.WinDLL("kernel32").GetConsoleMode(handle, ctypes.byref(wintypes.DWORD())))
    return True


class NoKeyError(EOFError):
    """The terminal is gone, so no key can come."""


class Terminal:
    """The terminal this program runs in."""

    def __init__(self) -> None:
        self._waiting: deque[str] = deque()

    @staticmethod
    def problem() -> str | None:
        """Why an email can't be shown here, or None."""
        if not (has_keyboard() and sys.stdout.isatty()):
            return (
                "This command shows your emails, so it runs only in a terminal window with you\n"
                "       at the keyboard. Its output can't go to a file or another program."
            )
        if not _acts_on_controls():
            return (
                "This terminal has no separate screen for full-screen programs, so your emails\n"
                "       would stay in its window. Use another one, such as Windows Terminal."
            )
        return None

    def size(self) -> tuple[int, int]:
        """Columns and lines."""
        size = shutil.get_terminal_size()
        return max(20, size.columns), max(10, size.lines)

    @contextmanager
    def private(self) -> Iterator[None]:
        """Print on the separate screen inside this block."""
        self._write(_ENTER + _CLEAR)
        try:
            with _single_keys():
                yield
        finally:
            self._write(_CLEAR + _LEAVE)

    def show(self, lines: list[str]) -> None:
        """Replace what is on the screen. `lines` may hold an email's text."""
        self._write(_CLEAR + "\n".join(printable(line) for line in lines))

    def _write(self, text: str) -> None:
        sys.stdout.write(text)
        sys.stdout.flush()

    def forget_keys(self) -> None:
        """Drop what was typed before the question was on the screen."""
        self._waiting.clear()
        if sys.platform == "win32":
            import msvcrt

            while msvcrt.kbhit():
                msvcrt.getwch()
        else:
            import termios

            termios.tcflush(sys.stdin.fileno(), termios.TCIFLUSH)

    def key(self) -> str:
        """The next key: a character in lower case, "\\n" for Enter, or "" for a key that
        types nothing, such as an arrow."""
        key = self._windows_key() if sys.platform == "win32" else self._posix_key()
        return "\n" if key == "\r" else key.lower()

    def _windows_key(self) -> str:
        if sys.platform != "win32":
            raise NotImplementedError
        import msvcrt

        # getwch doesn't return for a signal, so a closed window would go unnoticed.
        while not msvcrt.kbhit():
            time.sleep(_POLL_SECONDS)
        key = msvcrt.getwch()
        if key in "\x00\xe0":
            msvcrt.getwch()  # the second half of an arrow or a function key
            return ""
        if key == "\x03":
            raise KeyboardInterrupt
        return key

    def _posix_key(self) -> str:
        if sys.platform == "win32":
            raise NotImplementedError
        if self._waiting:
            return self._waiting.popleft()
        typed = os.read(sys.stdin.fileno(), 1_024)
        if not typed:
            raise NoKeyError("the terminal is gone")
        # Several keys can arrive at once, an arrow among them.
        self._waiting.extend(_ARROW_OR_FUNCTION_KEY.sub("", typed.decode("utf-8", "ignore")))
        return self._waiting.popleft() if self._waiting else ""


@contextmanager
def _single_keys() -> Iterator[None]:
    """Hand over each key as it is pressed, without showing it. Windows does so anyway."""
    if sys.platform == "win32":
        yield
        return
    import termios
    import tty

    stream = sys.stdin.fileno()
    before = termios.tcgetattr(stream)
    tty.setcbreak(stream)
    try:
        yield
    finally:
        termios.tcsetattr(stream, termios.TCSADRAIN, before)


def _acts_on_controls() -> bool:
    """Whether the terminal has the separate screen. On Windows, switch that on."""
    if sys.platform != "win32":
        return os.environ.get("TERM", "dumb") != "dumb"
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32")
    kernel32.GetStdHandle.restype = wintypes.HANDLE
    handle = wintypes.HANDLE(kernel32.GetStdHandle(-11))  # standard output
    mode = wintypes.DWORD()
    if not kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
        return False
    # ENABLE_VIRTUAL_TERMINAL_PROCESSING, in Windows 10 and later.
    return bool(kernel32.SetConsoleMode(handle, mode.value | 0x0004))
