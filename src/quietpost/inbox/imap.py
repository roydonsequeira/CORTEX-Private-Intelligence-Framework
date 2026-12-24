"""A client for a mail server (IMAP) that can only read.

It has the commands in `COMMANDS` and no others, so there is no code here that changes a
mailbox. EXAMINE opens a folder read-only, and BODY.PEEK reads an email without marking it
as read. Python's own imaplib isn't used, because it can do all the rest.

The connection is encrypted and the server's certificate checked before anything is sent.
Only a server on this computer may be used without that.

What a server answers is limited in size, and an error never holds the text of an email.
"""

from __future__ import annotations

import base64
import binascii
import re
import socket
import ssl
from collections import Counter
from collections.abc import Iterable, Iterator, Sequence
from contextlib import suppress
from dataclasses import dataclass
from datetime import date
from typing import Literal, NoReturn
from urllib.parse import quote, unquote, urlsplit

from quietpost.inbox.mime import Limits
from quietpost.network import ssl_context
from quietpost.terminal import printable
from quietpost.trust import guard

Command = Literal["CAPABILITY", "LOGIN", "LIST", "EXAMINE", "UID SEARCH", "UID FETCH", "LOGOUT"]
COMMANDS: frozenset[str] = frozenset(
    {"CAPABILITY", "LOGIN", "LIST", "EXAMINE", "UID SEARCH", "UID FETCH", "LOGOUT"}
)
TLS_PORT = 993

_CONNECT_SECONDS = 30.0
# Gmail can think for a while before it answers about a large folder.
_ANSWER_SECONDS = 120.0
# The numbers of every message of a folder come on one line.
_MAX_LINE = 32 * 1024 * 1024
_MAX_LITERAL = Limits().max_message_bytes + 64 * 1024
_MAX_LITERALS = 2_000
_BLOCK = 1024 * 1024
# RFC 7162 asks servers to take command lines of 8,192 bytes.
_MAX_COMMAND = 8_000
_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")

_LITERAL = re.compile(rb"\{(\d{1,10})\}$")
_REPLY = re.compile(rb"\* (?:(\d{1,10}) )?([A-Za-z][A-Za-z0-9-]*)(?: |$)")
_CODE = re.compile(rb"\[([A-Z][A-Z0-9-]*)(?: ([^\]]*))?\]")
_TOKEN = re.compile(rb'\s+|(\()|(\))|"((?:[^"\\]|\\.)*)"|([^\s()"]+)', re.DOTALL)
_ESCAPED = re.compile(rb"\\(.)", re.DOTALL)
_SECTION = re.compile(r"[1-9]\d*(\.[1-9]\d*)*(\.MIME)?|HEADER")
_ENCODED_LABEL = re.compile(rb"&([^-]*)-")

# What a server's answer is made of: a string, a list in parentheses, or NIL.
Value = bytes | list["Value"] | None


class MailServerError(Exception):
    """The sync can't go on. The message is for the person who started it."""


class SignInRefusedError(MailServerError):
    """The server didn't take the name and the password."""


class ConnectionEndedError(MailServerError):
    """The connection broke. What was stored is kept, so a new one can go on from there."""


class CommandRefusedError(MailServerError):
    """The server answered a command with NO or BAD."""


@dataclass(frozen=True)
class Account:
    """A mailbox on a server."""

    # What the owner signs in with, which is the address with most servers.
    name: str
    host: str
    port: int = TLS_PORT
    # False only for a server on this computer.
    tls: bool = True

    @property
    def is_gmail(self) -> bool:
        return self.host in ("imap.gmail.com", "imap.googlemail.com")

    def folder_url(self, folder: bytes) -> str:
        """What names a folder of this account in the mail store."""
        scheme = "imaps" if self.tls else "imap"
        host = f"[{self.host}]" if ":" in self.host else self.host
        return f"{scheme}://{quote(self.name, safe='')}@{host}:{self.port}/{quote(folder, safe='')}"

    @classmethod
    def of(cls, url: str) -> Account | None:
        """The account in a folder's URL, or None for the path of a file."""
        parts = urlsplit(url) if url.startswith(("imaps://", "imap://")) else None
        if parts is None or not parts.hostname:
            return None
        return cls(
            unquote(parts.username or ""),
            parts.hostname,
            parts.port or TLS_PORT,
            parts.scheme == "imaps",
        )


@dataclass(frozen=True)
class Folder:
    # As the server writes it, for sending it back.
    name: bytes
    # Lower case and with the backslash: "\\sent", "\\noselect" and so on.
    flags: frozenset[str]


@dataclass
class _Reply:
    """An answer that belongs to no command by itself, such as `* 7 FETCH (...)`."""

    kind: str
    # The rest of its lines, with each literal in a place of its own (every second one).
    # None for a literal that was too large to keep.
    pieces: list[bytes | None]


class MailServer:
    """A signed-in connection. Close it with `with`."""

    def __init__(self, connection: socket.socket) -> None:
        self._socket = connection
        self._file = connection.makefile("rb")
        self._number = 0
        self.capabilities: frozenset[str] = frozenset()
        # What was sent, by command, and how many bytes came back.
        self.sent: Counter[str] = Counter()
        self.received = 0

    @classmethod
    def sign_in(
        cls, account: Account, password: str, context: ssl.SSLContext | None = None
    ) -> MailServer:
        """Connect to the account's server and sign in. Raises MailServerError."""
        server = cls(_connect(account, context))
        try:
            server._greeting(account)
            server._login(account, password)
            for reply in server._run("CAPABILITY"):
                if reply.kind == "CAPABILITY":
                    names = (reply.pieces[0] or b"").decode("ascii", "replace").upper()
                    server.capabilities = frozenset(names.split())
        except BaseException:
            server.close()
            raise
        return server

    def __enter__(self) -> MailServer:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def log_out(self) -> None:
        """Say goodbye. Whatever goes wrong with that doesn't matter any more."""
        with suppress(MailServerError):
            for _ in self._run("LOGOUT"):
                pass
        self.close()

    def close(self) -> None:
        for part in (self._file, self._socket):
            with suppress(OSError):
                part.close()

    # --- What can be asked ------------------------------------------------------------

    def folders(self) -> list[Folder]:
        arguments = [b'""', b'"*"']
        if {"SPECIAL-USE", "LIST-EXTENDED"} <= self.capabilities:
            # Some servers say which folder is the Sent one only when they are asked.
            arguments.append(b"RETURN (SPECIAL-USE)")
        found = []
        for reply in self._run("LIST", *arguments):
            values = _values(reply.pieces) if reply.kind == "LIST" else []
            if len(values) >= 3 and isinstance(values[0], list) and isinstance(values[2], bytes):
                flags = {_text(flag).lower() for flag in values[0] if isinstance(flag, bytes)}
                found.append(Folder(values[2], frozenset(flags)))
        return found

    def examine(self, folder: bytes) -> int:
        """Open a folder for reading only. Returns its UIDVALIDITY: while that stays the
        same, a number in the folder always means the same email."""
        validity = 0
        for reply in self._run("EXAMINE", _quoted(folder)):
            if reply.kind == "OK":
                code = _CODE.match(reply.pieces[0] or b"")
                if code and code[1] == b"UIDVALIDITY" and (code[2] or b"").isdigit():
                    validity = int(code[2])
        if not validity:
            raise MailServerError(
                "The server gives its emails no lasting numbers, so Quietpost couldn't go on "
                "where it stopped."
            )
        return validity

    def search(self, since: date | None) -> list[int]:
        """The numbers of the open folder's emails, from a day on if there is one."""
        wanted = [b"UNDELETED"]
        if since:
            # Not strftime, which would name the month in the system's language.
            day = f"{since.day}-{_MONTHS[since.month - 1]}-{since.year}"
            wanted.append(b"SINCE " + day.encode("ascii"))
        found: set[int] = set()
        for reply in self._run("UID SEARCH", *wanted):
            if reply.kind == "SEARCH":
                found.update(int(n) for n in (reply.pieces[0] or b"").split() if n.isdigit())
        return sorted(found)

    def fetch(
        self, uids: Iterable[int] | range, items: Sequence[str]
    ) -> Iterator[tuple[int, dict[str, Value]]]:
        """`items` of emails of the open folder, each as it arrives. A `range` stands for
        every email with a number in it, whether there is one or not.

        The caller has to take them all. An email that is gone is left out. Raises
        CommandRefusedError at the end when the server didn't hand all of them over.
        """
        asked = uids if isinstance(uids, range) else set(uids)
        wanted = b"(" + b" ".join(_item(name) for name in ("UID", *items)) + b")"
        for reply in self._run("UID FETCH", number_set(uids), wanted):
            values = _values(reply.pieces) if reply.kind == "FETCH" else []
            if not values or not isinstance(values[0], list):
                continue
            fields = values[0]
            found = {
                _text(name).upper(): value
                for name, value in zip(fields[::2], fields[1::2], strict=False)
                if isinstance(name, bytes)
            }
            uid = number(found.get("UID"))
            # A server may also tell of an email that somebody else changes meanwhile.
            if uid is not None and uid in asked:
                yield uid, found

    # --- The protocol -----------------------------------------------------------------

    def _greeting(self, account: Account) -> None:
        first = self._read_reply()[0] or b""
        if not first.upper().startswith(b"* OK"):
            said = _said(first.removeprefix(b"* "))
            raise MailServerError(f"{account.host} doesn't take connections now: {said}")

    def _login(self, account: Account, password: str) -> None:
        try:
            name, secret = account.name.encode("ascii"), password.encode("ascii")
        except UnicodeEncodeError:
            raise MailServerError(
                "The name or the password has a character outside ASCII, which Quietpost can't "
                "send yet."
            ) from None
        try:
            for _ in self._run("LOGIN", _quoted(name), _quoted(secret)):
                pass
        except CommandRefusedError as error:
            raise SignInRefusedError(str(error)) from None

    def _run(self, command: Command, *arguments: bytes) -> Iterator[_Reply]:
        """Send a command, and yield what the server answers until it says it is done."""
        tag = self._send(command, arguments)
        while True:
            pieces = self._read_reply()
            first = pieces[0] or b""
            if first.startswith(tag + b" "):
                status = first[len(tag) + 1 :]
                if status[:2].upper() != b"OK":
                    raise CommandRefusedError(f"The server refused {command}: {_said(status)}")
                return
            head = _REPLY.match(first)
            if not head:
                self._unreadable()
            kind = head[2].decode("ascii").upper()
            if kind == "BYE" and command != "LOGOUT":
                raise ConnectionEndedError(f"The server ended the connection: {_said(first[2:])}")
            yield _Reply(kind, [first[head.end() :], *pieces[1:]])

    def _send(self, command: Command, arguments: Sequence[bytes]) -> bytes:
        """The only place that writes to the server."""
        self._number += 1
        tag = b"q%d" % self._number
        line = b" ".join([tag, command.encode("ascii"), *arguments])
        # A folder's name comes from the server, and a line break in it would begin a
        # command of its own.
        if command not in COMMANDS or re.search(rb"[\r\n\0]", line) or len(line) > _MAX_COMMAND:
            raise MailServerError(f"Quietpost made a {command} command that it may not send.")
        self.sent[command] += 1
        try:
            self._socket.sendall(line + b"\r\n")
        except OSError as error:
            raise ConnectionEndedError(_broken(error)) from None
        return tag

    def _read_reply(self) -> list[bytes | None]:
        """One answer: its line, and after each literal in it the rest of the line."""
        try:
            line = self._read_line()
            pieces: list[bytes | None] = [line]
            while literal := _LITERAL.search(line):
                pieces[-1] = line[: literal.start()]
                if len(pieces) > 2 * _MAX_LITERALS:
                    self._unreadable()
                pieces.append(self._read_literal(int(literal[1])))
                line = self._read_line()
                pieces.append(line)
        except OSError as error:
            raise ConnectionEndedError(_broken(error)) from None
        return pieces

    def _read_line(self) -> bytes:
        line = self._file.readline(_MAX_LINE)
        self.received += len(line)
        if not line.endswith(b"\n"):
            if len(line) == _MAX_LINE:
                self._unreadable()
            raise ConnectionEndedError("The connection to the mail server broke.")
        return line[:-1].removesuffix(b"\r")

    def _read_literal(self, size: int) -> bytes | None:
        """The bytes that a line announced. None, once they are read, if they are too many."""
        blocks, left = [], size
        while left:
            block = self._file.read(min(left, _BLOCK))
            if not block:
                raise ConnectionEndedError("The connection to the mail server broke.")
            left -= len(block)
            self.received += len(block)
            if size <= _MAX_LITERAL:
                blocks.append(block)
        return b"".join(blocks) if size <= _MAX_LITERAL else None

    @staticmethod
    def _unreadable() -> NoReturn:
        # Without what it was: it can be a piece of an email.
        raise MailServerError("The server's answer isn't one that a mail server gives.")


# --- Connecting ---------------------------------------------------------------------


def _connect(account: Account, context: ssl.SSLContext | None) -> socket.socket:
    host, port = account.host, account.port
    route = guard.mail_route(host, port, only_here=not account.tls)
    try:
        plain = guard.connect(route, host, port, _CONNECT_SECONDS)
    except guard.Refused as refused:
        raise MailServerError(str(refused)) from None
    except OSError as error:
        raise MailServerError(f"Can't reach {host}, port {port}: {error}") from None
    if not account.tls:
        plain.settimeout(_ANSWER_SECONDS)
        return plain
    try:
        found = context or ssl_context()
        checked = ssl.create_default_context() if isinstance(found, bool) else found
        encrypted = checked.wrap_socket(plain, server_hostname=host)
    except ssl.SSLCertVerificationError as error:
        plain.close()
        raise MailServerError(
            f"{host} can't show that it is {host}: {error.verify_message or 'its certificate is wrong'}. "
            "The password wasn't sent."
        ) from None
    except OSError as error:
        plain.close()
        raise MailServerError(
            f"{host} doesn't begin an encrypted connection on port {port} ({error}). The password "
            f"wasn't sent. The port for encrypted mail reading is normally {TLS_PORT}."
        ) from None
    encrypted.settimeout(_ANSWER_SECONDS)
    return encrypted


def _broken(error: OSError) -> str:
    why = "it didn't answer in time" if isinstance(error, TimeoutError) else str(error)
    return f"The connection to the mail server broke: {why}"


def _said(status: bytes) -> str:
    """A server's own explanation, as one short line that a terminal can show."""
    return printable(status.decode("utf-8", "replace")).strip()[:200]


# --- Writing arguments ----------------------------------------------------------------


def _quoted(text: bytes) -> bytes:
    return b'"' + text.replace(b"\\", b"\\\\").replace(b'"', b'\\"') + b'"'


_ITEMS = frozenset(
    {"UID", "FLAGS", "RFC822.SIZE", "BODYSTRUCTURE", "X-GM-THRID", "X-GM-LABELS", "BODY[]"}
)


def _item(name: str) -> bytes:
    """What to ask for. The contents of an email only with PEEK, which leaves it unread."""
    if name not in _ITEMS and not (
        name.startswith("BODY[") and name[-1] == "]" and _SECTION.fullmatch(name[5:-1])
    ):
        raise ValueError(f"not something to ask a mail server for: {name}")
    return name.replace("BODY[", "BODY.PEEK[").encode("ascii")


def number_set(uids: Iterable[int] | range) -> bytes:
    """Numbers as IMAP writes them: 1:4,9,12:13."""
    if isinstance(uids, range):
        return b"%d:%d" % (uids[0], uids[-1])
    runs: list[list[int]] = []
    for uid in sorted(uids):
        if runs and uid == runs[-1][1] + 1:
            runs[-1][1] = uid
        else:
            runs.append([uid, uid])
    return b",".join(b"%d" % a if a == b else b"%d:%d" % (a, b) for a, b in runs)


# --- Reading answers --------------------------------------------------------------------


def _values(pieces: Sequence[bytes | None]) -> list[Value]:
    """The strings and lists of an answer. No recursion: a sender decides how deep the
    structure of an email goes."""
    found: list[Value] = []
    open_lists = [found]
    for place, piece in enumerate(pieces):
        if place % 2:  # a literal
            open_lists[-1].append(piece)
            continue
        at, text = 0, piece or b""
        while at < len(text):
            token = _TOKEN.match(text, at)
            if not token:
                MailServer._unreadable()
            at = token.end()
            begins, ends, quoted, atom = token.groups()
            if begins:
                inner: list[Value] = []
                open_lists[-1].append(inner)
                open_lists.append(inner)
            elif ends:
                open_lists.pop()
                if not open_lists:
                    MailServer._unreadable()
            elif quoted is not None:
                open_lists[-1].append(_ESCAPED.sub(rb"\1", quoted))
            elif atom is not None:
                open_lists[-1].append(None if atom.upper() == b"NIL" else atom)
    if len(open_lists) > 1:
        MailServer._unreadable()
    return found


def _text(value: bytes) -> str:
    return value.decode("ascii", "replace")


def number(value: Value) -> int | None:
    """A value as a number, or None when it is anything else."""
    return int(value) if isinstance(value, bytes) and value.isdigit() and len(value) < 20 else None


def label_text(raw: bytes) -> str:
    """A label's name. IMAP writes letters outside ASCII in a UTF-7 of its own."""

    def decoded(run: re.Match[bytes]) -> bytes:
        if not run[1]:
            return b"&"
        packed = run[1].replace(b",", b"/")
        try:
            letters = base64.b64decode(packed + b"=" * (-len(packed) % 4), validate=True)
            return letters.decode("utf-16-be").encode("utf-8")
        except (binascii.Error, UnicodeError):
            return run[0]

    return _ENCODED_LABEL.sub(decoded, raw).decode("utf-8", "replace")
