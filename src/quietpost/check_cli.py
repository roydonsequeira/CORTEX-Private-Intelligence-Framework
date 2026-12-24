"""`quietpost check-audit`: the owner of a mailbox says how often the audit is right on it.

It reads the file into a temporary folder, shows a random sample of the emails one at a
time, and asks what each one is (audit/check.py). What leaves the folder is a file of
counts. The emails are shown on the terminal's separate screen, and only when a person is
at the terminal: a program that runs this command and reads its output gets none of them.
"""

from __future__ import annotations

import json
import secrets
import signal
import sqlite3
import sys
import tempfile
import threading
import time
from collections import Counter
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from math import ceil
from pathlib import Path
from typing import Any

from quietpost import __version__, mail_cli
from quietpost.audit import check, waiting
from quietpost.audit.breaches import CatalogueError, refresh_catalogue
from quietpost.inbox.html_text import cut
from quietpost.inbox.letter import letter_blocks
from quietpost.inbox.mbox import NotAnMboxError, import_mbox
from quietpost.inbox.signals import VERSION as SIGNALS_VERSION
from quietpost.inbox.signals import refresh_signals
from quietpost.inbox.store import InboxStore
from quietpost.terminal import MAX_WIDTH, NoKeyError, Terminal, fitted, wrapped

_FAIL = "[FAIL]"
_PREFIX = "quietpost-check-"
_STORE = "inbox.db"
_ANSWERS = "answers.json"
# Enough of an email to say what it is.
_MAX_TEXT = 50_000
_MAX_HOSTS = 6
_KEYS = "space: more of the email   b: back   s: skip this question   q: stop"


# --- The command --------------------------------------------------------------------


def check_audit(
    path: Path,
    keep: Path | None = None,
    out: Path | None = None,
    breach_list: bool = False,
    terminal: Terminal | None = None,
) -> int:
    """Ask the owner about the mail in `path`, and write how often the audit was right."""
    problem = (
        (Terminal.problem() if terminal is None else None)
        or mail_cli.not_a_mail_file(path)
        or (_not_ours(keep) if keep else None)
    )
    if problem:
        print(f"{_FAIL} {problem}")
        return 1
    terminal = terminal or Terminal()
    result = _result_file(out)
    if keep:
        keep.mkdir(parents=True, exist_ok=True)
        return _check(path, keep, result, breach_list, terminal, kept=True)
    _delete_leftovers()
    finished = threading.Event()
    with mail_cli.stopping_cleans_up(), _closing_the_window_cleans_up(finished):
        folder = Path(tempfile.mkdtemp(prefix=_PREFIX))
        try:
            return _check(path, folder, result, breach_list, terminal, kept=False)
        finally:
            deleted = mail_cli.delete_folder(folder, "a copy of your mail")
            # Before anything else: printing to a closed window can block, and so does
            # taking the handler away while it waits for this.
            finished.set()
            if deleted:
                print("The temporary copy of your mail is deleted.")


def _not_ours(folder: Path) -> str | None:
    """Why a folder can't be used to keep a check in, or None."""
    if folder.is_dir() and any(folder.iterdir()) and not (folder / _ANSWERS).is_file():
        return f"{folder} holds other files. Name a new folder, or one an earlier check was kept in."
    if folder.exists() and not folder.is_dir():
        return f"{folder} is a file. Name a folder."
    return None


def _result_file(out: Path | None) -> Path:
    """Where the counts go. An earlier result is never written over."""
    if out:
        return out
    name = f"quietpost-check-{datetime.now():%Y-%m-%d}"
    tries = (Path.cwd() / f"{name}{f'-{n}' if n > 1 else ''}.json" for n in range(1, 1_000))
    return next(path for path in tries if not path.exists())


def leftover_copies() -> list[Path]:
    """The folders that checks left when the computer lost power, for example, and that of
    one that is running."""
    found = Path(tempfile.gettempdir()).glob(f"{_PREFIX}*")
    return sorted(folder for folder in found if (folder / _STORE).is_file())


def _delete_leftovers() -> None:
    """Delete what earlier checks left. The files of one that is running can't be deleted on
    Windows, and elsewhere stay readable to it."""
    for folder in leftover_copies():
        if mail_cli.delete_folder(folder, "a copy of your mail"):
            print("Deleted the copy of your mail that an interrupted check had left.")


@contextmanager
def _closing_the_window_cleans_up(finished: threading.Event) -> Iterator[None]:
    """On Windows, a program whose window is closed ends as soon as it has been told. Wait
    in that call until the folder is deleted; the system allows five seconds."""
    if sys.platform != "win32":
        yield
        return
    import _thread
    import ctypes
    from ctypes import wintypes

    def closing(event: int) -> bool:
        if event < 2:  # Ctrl+C and Ctrl+Break, which Python handles
            return False
        _thread.interrupt_main(signal.SIGTERM)
        finished.wait(4.5)
        return True

    handler = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.DWORD)(closing)
    kernel32 = ctypes.WinDLL("kernel32")
    kernel32.SetConsoleCtrlHandler(handler, True)
    try:
        yield
    finally:
        kernel32.SetConsoleCtrlHandler(handler, False)


# --- One check ----------------------------------------------------------------------


@dataclass
class _Session:
    """The answers so far. A kept folder holds them for the next time."""

    seed: str
    answers: check.Answers = field(default_factory=dict)
    file: Path | None = None

    @classmethod
    def open(cls, folder: Path, kept: bool) -> _Session:
        file = folder / _ANSWERS if kept else None
        if file and file.is_file():
            stored = json.loads(file.read_text(encoding="utf-8"))
            return cls(stored["seed"], {(q, key): a for q, key, a in stored["answers"]}, file)
        session = cls(secrets.token_hex(8), {}, file)
        session.save()
        return session

    def save(self) -> None:
        if self.file:
            rows = [[*names, answer] for names, answer in self.answers.items()]
            text = json.dumps({"seed": self.seed, "answers": rows}, ensure_ascii=False)
            self.file.write_text(text, encoding="utf-8")


def _check(
    path: Path, folder: Path, result: Path, breach_list: bool, terminal: Terminal, kept: bool
) -> int:
    try:
        session = _Session.open(folder, kept)
        with InboxStore(folder / _STORE) as store:
            if not _read(store, path, breach_list):
                return 1
            print("Choosing emails to ask about...")
            found = check.sheets(store, session.seed)
            interview = _Interview(store, found, session, terminal, result)
            with terminal.private():
                interview.run(kept)
            return _finish(interview, folder if kept else None)
    except KeyboardInterrupt:
        print("\nStopped before the first question. Nothing was written.")
        return 130
    except (NotAnMboxError, CatalogueError, OSError, sqlite3.Error, json.JSONDecodeError) as error:
        print(f"{_FAIL} {error}")
        return 1


def _read(store: InboxStore, path: Path, breach_list: bool) -> bool:
    """Fill the store. False when nothing can be asked about this file."""
    others = [s for s in store.sources() if s.path != str(path.resolve())]
    for source in others:
        store.remove_source(source.id)
    started = time.monotonic()
    interactive = sys.stdout.isatty()
    import_mbox(
        store,
        path,
        progress=mail_cli.show_progress if interactive else None,
        workers=mail_cli.workers_for(path.stat().st_size),
    )
    if interactive:
        print("\r" + " " * 60 + "\r", end="")
    refresh_signals(store)
    print(f"Read {store.message_count():,} emails in {time.monotonic() - started:.0f} s.")
    if breach_list:
        refresh_catalogue(store)
    if not any(s["sender"] == "owner" for s in store.iter_signals()):
        print(f"{_FAIL} No email in this file has Gmail's label Sent, so nothing shows whom you write to.")
        print("       Export all your mail in Google Takeout. If your Gmail isn't in English, that")
        print("       label has another name, which Quietpost doesn't know yet.")
        return False
    return True


class _StopError(Exception):
    """The owner asked to stop."""


class _SkipError(Exception):
    """The owner asked for the next question."""


@dataclass
class _Interview:
    """The questions, in rounds. Counts are written after every question."""

    store: InboxStore
    sheets: list[check.Sheet]
    session: _Session
    terminal: Terminal
    result: Path
    problem: str = ""

    def run(self, kept: bool) -> None:
        self.terminal.forget_keys()
        rounds = ceil(check.STEPS / check.STEPS_PER_ROUND)
        started = False
        try:
            for number in range(1, rounds + 1):
                step = number * check.STEPS_PER_ROUND
                left = [
                    (sheet.question, items)
                    for sheet in self.sheets
                    if (items := sheet.to_ask(step, self.session.answers, self.session.seed))
                ]
                if not left:
                    continue
                name = f"Round {number} of {rounds}"
                self._pause(name, sum(len(items) for _, items in left), started, kept)
                started = True
                for index, (question, items) in enumerate(left, 1):
                    try:
                        self._ask_all(question, items, f"{name}, question {index} of {len(left)}")
                    except _SkipError:
                        pass
                    finally:
                        self.write()
        except (_StopError, KeyboardInterrupt, NoKeyError):
            return

    def _pause(self, name: str, left: int, started: bool, kept: bool) -> None:
        if not started:
            kept_or_not = (
                f"Your mail and your answers stay in {self.session.file.parent}."
                if kept and self.session.file
                else "Your mail was read into a temporary folder, which is deleted at the end."
            )
            lines = [
                "You'll see emails from this file, one at a time, and say what each one is.",
                "Your answers show how often the audit is right on your mail.",
                "",
                "What an email says stays on this screen, which the window forgets at the end.",
                f"Only counts are written, to {self.result}.",
                kept_or_not,
            ]
        else:
            lines = [
                "This round is done, and its counts are written.",
                "Another round makes them more exact.",
            ]
        lines += ["", f"{name} has {left:,} questions. You can stop at any of them."]
        lines += ["", "Enter: start   q: stop here"]
        width = min(MAX_WIDTH, self.terminal.size()[0] - 1)
        self.terminal.show([part for line in lines for part in wrapped(line, width) or [line]])
        while (key := self.terminal.key()) != "\n":
            if key == "q":
                raise _StopError

    def _ask_all(self, question: check.Question, items: list[check.Item], title: str) -> None:
        position = 0
        while position < len(items):
            item = items[position]
            answer = self._ask(question, item, f"{title}. Email {position + 1} of {len(items)}")
            if answer is None:
                position = max(0, position - 1)
                continue
            self.session.answers[(question.name, item.key)] = answer
            self.session.save()
            position += 1

    def _ask(self, question: check.Question, item: check.Item, title: str) -> str | None:
        """The answer about one email, or None to go back to the one before."""
        head, body = _letter(self.store, item, min(MAX_WIDTH, self.terminal.size()[0] - 1))
        first, answer, page = question, "", 0
        while True:
            columns, height = self.terminal.size()
            width = min(MAX_WIDTH, columns - 1)
            foot = [
                "",
                question.text,
                *(f"  {choice.key}  {choice.label}" for choice in question.choices),
                _KEYS,
            ]
            room = max(3, height - len(head) - len(foot) - 4)
            pages = max(1, -(-len(body) // room))
            page %= pages
            lines = body[page * room : (page + 1) * room]
            rule = "-" * width
            where = f"{title}   (part {page + 1} of {pages} of this email)" if pages > 1 else title
            around = [fitted(line, width) for line in (where, *foot)]
            self.terminal.show([around[0], *head, rule, *lines, rule, *around[1:]])
            key = self.terminal.key()
            if key == "q":
                raise _StopError
            if key == "s":
                raise _SkipError
            if key == "b" and not answer:
                return None
            if key == "b":
                question, answer = first, ""
            if key == " ":
                page += 1
            for choice in question.choices:
                if choice.key == key:
                    answer += choice.answer
                    if choice.then is None:
                        return answer
                    question = choice.then
                    break

    def report(self) -> dict[str, Any]:
        """The counts. Nothing in it comes from an email."""
        return {
            "what": "How often the audit is right on one person's mailbox, by its owner's answers "
            "about random samples. Counts only.",
            "command": "quietpost check-audit FILE",
            "date": datetime.now(UTC).date().isoformat(),
            "quietpost": __version__,
            "signals_version": SIGNALS_VERSION,
            "waiting_version": waiting.VERSION,
            "messages": self.store.message_count(),
            **check.report(self.sheets, self.session.answers),
        }

    def write(self) -> None:
        report = self.report()
        if not any(result["asked"] for result in report["results"].values()):
            return
        try:
            self.result.write_text(json.dumps(report, indent=1) + "\n", encoding="utf-8")
            self.problem = ""
        except OSError as error:
            self.problem = f"{_FAIL} The counts couldn't be written: {error}"


# --- An email on the screen ---------------------------------------------------------


def _letter(store: InboxStore, item: check.Item, width: int) -> tuple[list[str], list[str]]:
    """What stands above the line, and the email's text below it, as lines. All of it is
    outside text; Terminal.show makes it safe to print."""
    message = store.get_message(item.message_id)
    assert message is not None
    sender = f"{message['from_name']} <{message['from_addr']}>".strip()
    to = ", ".join([*message["to_addrs"], *message["cc_addrs"]])
    head = [
        f"From     {sender}",
        f"To       {to}",
        f"Date     {(message['date'] or message['date_raw'])[:16].replace('T', ' ')}",
        f"Subject  {message['subject']}",
    ]
    folder = [name for name in ("Spam", "Trash") if name in message["gm_labels"]]
    if folder:
        head.append(f"In       {folder[0]}")
    if message["attachments"]:
        names = ", ".join(name or "without a name" for name, _size in message["attachments"])
        head.append(f"Files    {names}")
    if item.note:
        head.insert(0, f"About    {item.note}")
    lines = []
    hosts: Counter[str] = Counter()
    text = message["text"][:_MAX_TEXT]
    for block in letter_blocks(text, cut(message["marks"], len(text))):
        links = [piece.link for piece in block.pieces if piece.link] + block.links
        hosts.update(link.host for link in links if link.host)
        if block.kind == "image":
            continue
        words = "".join(
            piece.text + (f" [really goes to {piece.link.host}]" if piece.link and piece.link.claims else "")
            for piece in block.pieces
        ).strip("\n")
        lines += wrapped(f"[hidden in the email: {words}]" if block.kind == "hidden" else words, width)
        lines.append("")
    if hosts:
        named = [host for host, _ in hosts.most_common(_MAX_HOSTS)]
        more = f" and {len(hosts) - len(named)} more" if len(hosts) > len(named) else ""
        lines += wrapped(f"[Links go to: {', '.join(named)}{more}]", width)
    if not lines:
        lines = ["(This email has no text.)"]
    return [fitted(line, width) for line in head], lines


# --- The result -----------------------------------------------------------------------


def _finish(interview: _Interview, kept: Path | None) -> int:
    report = interview.report()
    if not any(result["asked"] for result in report["results"].values()):
        print("Too little was answered to count, so nothing was written.")
        return 0
    interview.write()
    _print_result(report, print)
    print()
    print(interview.problem or f"The counts are in {interview.result}. Nothing in it comes from an email.")
    if kept:
        print(f"Your mail and your answers are in {kept}. To go on, run the command again with")
        print("the same --keep. To delete them, delete that folder.")
    return 1 if interview.problem else 0


def _percent(result: dict[str, Any]) -> str:
    if result["share"] is None:
        return "-"
    low, high = result["interval_95"]
    return f"{100 * result['share']:.0f}% ({100 * low:.0f} to {100 * high:.0f})"


def _print_result(report: dict[str, Any], line: Callable[[str], None]) -> None:
    line(f"\n{'':34}{'found':>8}{'asked':>7}{'right':>7}  {'share right':17}of what is there, found")
    for name, result in report["results"].items():
        if not result["found"]:
            continue
        recall = result.get("recall")
        caught = ""
        if recall and recall["share"] is not None:
            known = f"{recall['found']} of {recall['there']}, " if "there" in recall else "about "
            caught = known + _percent(recall)
        line(
            f"{check.KINDS[name].label:34}{result['found']:8,}{result['settled']:7}"
            f"{result['right']:7}  {_percent(result):17}{caught}".rstrip()
        )
    line("\nIn brackets: where the share lies with 95% confidence, given how few were asked about.")
