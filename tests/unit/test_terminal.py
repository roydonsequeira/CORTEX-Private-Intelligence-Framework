"""What an email may do to a terminal: nothing."""

from __future__ import annotations

import io
import os
import select
import subprocess
import sys
import time
from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st

from quietpost.demo import generate
from quietpost.terminal import columns, fitted, has_keyboard, printable, wrapped

ESC = chr(0x1B)
CSI = chr(0x9B)  # the one-character form of ESC [
BELL = chr(0x07)
OVERRIDE = "\N{RIGHT-TO-LEFT OVERRIDE}"


@pytest.mark.parametrize(
    ("text", "shown"),
    [
        (f"{ESC}[2J{ESC}[Hgone", "[2J[Hgone"),
        (f"{ESC}]52;c;cm0gLXJm{BELL}clipboard", "]52;c;cm0gLXJmclipboard"),
        (f"{CSI}6nask", "6nask"),
        ("two\r\nlines\bx", "twolinesx"),
        (f"pay {OVERRIDE}moc.knab", "pay moc.knab"),
        ("soft\N{SOFT HYPHEN}ly\N{ZERO WIDTH SPACE}", "softly"),
        ("a\tb\N{LINE SEPARATOR}c", "a b c"),
        ("\ud800 half a pair", " half a pair"),
    ],
)
def test_what_a_terminal_would_act_on_is_dropped(text: str, shown: str) -> None:
    assert printable(text) == shown


@pytest.mark.parametrize(
    "text",
    [
        "\N{DEVANAGARI LETTER KA}\N{DEVANAGARI SIGN VIRAMA}\N{ZERO WIDTH JOINER}\N{DEVANAGARI LETTER SSA}",
        "\N{WOMAN}\N{ZERO WIDTH JOINER}\N{PERSONAL COMPUTER}",
        "₹499, naïve, 東京",
    ],
)
def test_writing_is_kept(text: str) -> None:
    assert printable(text) == text


@given(st.text(max_size=300), st.integers(10, 60))
def test_no_line_is_wider_than_the_terminal(text: str, width: int) -> None:
    lines = wrapped(text, width)
    for line in lines:
        assert sum(map(columns, line)) <= width
        assert printable(line) == line
        assert "\n" not in line and "\r" not in line
    # Nothing is lost but spaces.
    kept = "".join("".join(lines).split())
    assert kept == "".join("".join(printable(part) for part in text.splitlines()).split())


def test_an_empty_input_is_no_keyboard() -> None:
    """Windows' NUL, which a scheduled task gets, says that it is a terminal."""
    code = "from quietpost.terminal import has_keyboard; print(has_keyboard())"
    done = subprocess.run(
        [sys.executable, "-c", code],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert done.stdout.strip() == "False", done.stderr


def test_a_program_without_any_input_has_no_keyboard(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "stdin", None)
    assert has_keyboard() is False


@pytest.mark.skipif(sys.platform != "win32", reason="Only Windows is asked for its console")
def test_an_input_without_a_file_has_no_keyboard(monkeypatch: pytest.MonkeyPatch) -> None:
    class StandIn(io.StringIO):
        def isatty(self) -> bool:
            return True

    monkeypatch.setattr(sys, "stdin", StandIn())
    assert has_keyboard() is False


def test_a_line_breaks_between_words() -> None:
    assert wrapped("one two three\n\n> four", 8) == ["one two", "three", "", "> four"]
    assert wrapped("abcdefghijkl mn", 5) == ["abcde", "fghij", "kl mn"]
    assert wrapped("東京東京東京", 8) == ["東京東京", "東京"]
    assert wrapped("one two three", 10) == ["one two", "three"]
    assert fitted("東京 x", 4) == "東京"
    # An accent that stands on the letter before it takes no column.
    accented = "e\N{COMBINING ACUTE ACCENT}" * 5
    assert fitted(accented, 5) == accented


@pytest.mark.skipif(sys.platform == "win32", reason="needs a pseudo-terminal of Linux or macOS")
def test_a_check_in_a_real_terminal(tmp_path: Path) -> None:
    if sys.platform == "win32":
        return
    import pty

    mbox, labels = generate(size=250).write(tmp_path / "takeout")
    temporary, start = tmp_path / "temporary", tmp_path / "start"
    temporary.mkdir()
    start.mkdir()
    source = Path(__file__).resolve().parents[2] / "src"
    pid, terminal = pty.fork()
    if pid == 0:
        os.chdir(start)
        os.environ.update(TMPDIR=str(temporary), TERM="xterm", PYTHONPATH=str(source))
        command = [sys.executable, "-m", "quietpost.cli", "check-audit", str(mbox)]
        os.execv(command[0], command)
    shown = ""

    def wait(what: str) -> None:
        nonlocal shown
        end = time.monotonic() + 60
        while what not in shown and time.monotonic() < end:
            if select.select([terminal], [], [], 0.2)[0]:
                try:
                    shown += os.read(terminal, 65_536).decode("utf-8", "replace")
                except OSError:  # the program has ended
                    break
        assert what in shown, shown[-2_000:]

    wait("Enter: start")
    assert len(list(temporary.iterdir())) == 1
    os.write(terminal, b"\n")
    wait("Email 1 of")
    os.write(terminal, b"\x1b[A")  # an arrow key
    os.write(terminal, b"nn")
    wait("Email 3 of")
    os.write(terminal, b"n" * 5 + b"q")
    wait("The temporary copy of your mail is deleted.")
    _, status = os.waitpid(pid, 0)
    assert os.waitstatus_to_exitcode(status) == 0
    enter, leave = f"{ESC}[?1049h", f"{ESC}[?1049l"
    assert (shown.count(enter), shown.count(leave)) == (1, 1)
    outside = shown[: shown.index(enter)] + shown[shown.index(leave) :]
    assert "@" not in outside
    assert list(temporary.iterdir()) == []
    assert [path.suffix for path in start.iterdir()] == [".json"]
