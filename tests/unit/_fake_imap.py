"""A mail server on this computer that keeps every command it gets.

It has the commands that a client needs for reading, and answers anything else with BAD, so
a client that sends one fails. With `gmail`, it has Gmail's extensions and one folder with
all the mail. It is written from the standard (RFC 3501, RFC 9051) and shares no code with
the client. tests/integration/test_greenmail.py runs the client against somebody else's.
"""

import re
import socket
import socketserver
import ssl
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field
from datetime import date, datetime
from email import message_from_bytes
from email.message import Message
from typing import Any

NAME, PASSWORD = "me@home.example", "abcd efgh"
ALL_MAIL = b"[Gmail]/All Mail"
READ_ONLY = {"CAPABILITY", "LOGIN", "LIST", "EXAMINE", "UID SEARCH", "UID FETCH", "LOGOUT"}


@dataclass
class Mail:
    raw: bytes
    seen: bool = False
    labels: list[bytes] = field(default_factory=list)
    thread: int = 0
    received: date = date(2026, 12, 1)
    flags: list[bytes] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.raw = re.sub(rb"\r?\n", b"\r\n", self.raw)


@dataclass
class FakeFolder:
    mail: dict[int, Mail] = field(default_factory=dict)
    validity: int = 7
    attributes: bytes = b"\\HasNoChildren"

    def add(self, mail: Mail) -> int:
        uid = max(self.mail, default=100) + 1
        self.mail[uid] = mail
        return uid


class FakeImap:
    def __init__(self, gmail: bool = False, tls: ssl.SSLContext | None = None) -> None:
        self.gmail = gmail
        self.folders: dict[bytes, FakeFolder] = {}
        if gmail:
            self.folders[b"INBOX"] = FakeFolder()
            self.folders[b"[Gmail]"] = FakeFolder(attributes=b"\\Noselect \\HasChildren")
            self.folders[ALL_MAIL] = FakeFolder(attributes=b"\\All \\HasNoChildren")
        self.capabilities = b"IMAP4rev1 UNSELECT IDLE" + (b" X-GM-EXT-1" if gmail else b"")
        self.password = PASSWORD
        self.greeting = b"* OK ready"
        # Every line that came, without its tag.
        self.commands: list[bytes] = []
        self.connections = 0
        # Emails that the server fails to hand over, by UID.
        self.broken: set[int] = set()
        # Folders that it lists and doesn't open.
        self.closed: set[bytes] = set()
        # Ends the connection before the answer to a command for which this is true.
        self.hang_up: Callable[[bytes], bool] = lambda command: False
        # Changes an answer before it is sent.
        self.rewrite: Callable[[bytes, bytes], bytes] = lambda command, answer: answer
        fake = self

        class Handler(socketserver.StreamRequestHandler):
            def handle(self) -> None:
                fake.connections += 1
                with suppress(OSError):
                    _Session(fake, self.rfile.readline, self.wfile.write).run()

        class Server(socketserver.ThreadingTCPServer):
            daemon_threads = True
            allow_reuse_address = False

            def get_request(self) -> tuple[socket.socket, Any]:
                connection, address = super().get_request()
                return (
                    tls.wrap_socket(connection, server_side=True) if tls else connection
                ), address

            def handle_error(self, request: object, client_address: object) -> None:
                pass  # a client that didn't like the certificate

        self._server = Server(("127.0.0.1", 0), Handler)
        self.port: int = self._server.server_address[1]
        threading.Thread(target=self._server.serve_forever, args=(0.02,), daemon=True).start()

    @property
    def all_mail(self) -> FakeFolder:
        return self.folders[ALL_MAIL]

    def names(self) -> list[str]:
        """The commands that came, without their arguments."""
        found = []
        for line in self.commands:
            first, _, rest = line.decode("latin-1").partition(" ")
            found.append(f"{first} {rest.partition(' ')[0]}" if first == "UID" else first)
        return found

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()


@contextmanager
def fake_imap(gmail: bool = False, tls: ssl.SSLContext | None = None) -> Iterator[FakeImap]:
    server = FakeImap(gmail, tls)
    try:
        yield server
    finally:
        server.close()


class _Session:
    def __init__(
        self, fake: FakeImap, read_line: Callable[[], bytes], write: Callable[[bytes], object]
    ) -> None:
        self.fake = fake
        self.read_line = read_line
        self.write = write
        self.signed_in = False
        self.folder: FakeFolder | None = None

    def run(self) -> None:
        self.write(self.fake.greeting + b"\r\n")
        while line := self.read_line():
            tag, _, command = line.rstrip(b"\r\n").partition(b" ")
            self.fake.commands.append(command)
            if self.fake.hang_up(command):
                return
            answer = self.fake.rewrite(command, self.answer(command)).replace(b"TAG ", tag + b" ")
            self.write(answer)
            if command == b"LOGOUT":
                return

    def answer(self, command: bytes) -> bytes:
        name, _, rest = command.partition(b" ")
        if name == b"UID":
            name, _, rest = rest.partition(b" ")
            name = b"UID " + name
        if name == b"CAPABILITY":
            return b"* CAPABILITY %s\r\nTAG OK done\r\n" % self.fake.capabilities
        if name == b"LOGOUT":
            return b"* BYE see you\r\nTAG OK done\r\n"
        if name == b"LOGIN":
            wanted = _quoted(NAME.encode()) + b" " + _quoted(self.fake.password.encode())
            self.signed_in = rest == wanted
            if self.signed_in:
                return b"TAG OK welcome\r\n"
            return b"TAG NO [AUTHENTICATIONFAILED] Invalid credentials (Failure)\r\n"
        if not self.signed_in:
            return b"TAG BAD sign in first\r\n"
        if name == b"LIST":
            return self.list_folders()
        if name == b"EXAMINE":
            return self.examine(rest)
        if self.folder and name == b"UID SEARCH":
            return self.search(rest)
        if self.folder and name == b"UID FETCH":
            return self.fetch(self.folder, rest)
        return b"TAG BAD unknown command\r\n"

    def list_folders(self) -> bytes:
        lines = []
        for name, folder in self.fake.folders.items():
            if re.search(rb"[^ -~]", name):
                written = b"{%d}\r\n%s" % (len(name), name)
            else:
                written = _quoted(name)
            lines.append(b'* LIST (%s) "/" %s\r\n' % (folder.attributes, written))
        return b"".join(lines) + b"TAG OK done\r\n"

    def examine(self, rest: bytes) -> bytes:
        name = re.sub(rb"\\(.)", rb"\1", rest[1:-1])
        self.folder = None if name in self.fake.closed else self.fake.folders.get(name)
        if self.folder is None:
            return b"TAG NO [NONEXISTENT] Unknown Mailbox: %s (Failure)\r\n" % name
        return (
            b"* FLAGS (\\Seen \\Deleted)\r\n* OK [PERMANENTFLAGS ()] none\r\n"
            b"* OK [UIDVALIDITY %d] UIDs valid.\r\n* %d EXISTS\r\n* 0 RECENT\r\n"
            b"TAG OK [READ-ONLY] opened\r\n" % (self.folder.validity, len(self.folder.mail))
        )

    def search(self, rest: bytes) -> bytes:
        assert self.folder
        found = []
        since = re.fullmatch(rb"UNDELETED(?: SINCE (\S+))?", rest)
        if not since:
            return b"TAG BAD can't search for that\r\n"
        first = datetime.strptime(since[1].decode(), "%d-%b-%Y").date() if since[1] else date.min
        for uid, mail in self.folder.mail.items():
            if mail.received >= first and b"\\Deleted" not in mail.flags:
                found.append(b" %d" % uid)
        return b"* SEARCH%s\r\nTAG OK done\r\n" % b"".join(found)

    def fetch(self, folder: FakeFolder, rest: bytes) -> bytes:
        numbers, _, wanted = rest.partition(b" ")
        items = wanted[1:-1].split(b" ")
        asked: set[int] = set()
        for run in numbers.split(b","):
            low, _, high = run.partition(b":")
            asked.update(range(int(low), int(high or low) + 1))
        answers, failed = [], False
        for place, (uid, mail) in enumerate(sorted(folder.mail.items()), 1):
            if uid not in asked:
                continue
            if uid in self.fake.broken and any(item.startswith(b"BODY") for item in items):
                failed = True
                continue
            fields = b" ".join(self.item(uid, mail, item) for item in items)
            answers.append(b"* %d FETCH (%s)\r\n" % (place, fields))
        end = b"TAG NO Some messages could not be FETCHed (Failure)" if failed else b"TAG OK done"
        return b"".join(answers) + end + b"\r\n"

    def item(self, uid: int, mail: Mail, item: bytes) -> bytes:
        if item == b"UID":
            return b"UID %d" % uid
        if item == b"FLAGS":
            return b"FLAGS (%s)" % b" ".join([*mail.flags, *([b"\\Seen"] if mail.seen else [])])
        if item == b"RFC822.SIZE":
            return b"RFC822.SIZE %d" % len(mail.raw)
        if item == b"X-GM-THRID" and self.fake.gmail:
            return b"X-GM-THRID %d" % mail.thread
        if item == b"X-GM-LABELS" and self.fake.gmail:
            return b"X-GM-LABELS (%s)" % b" ".join(_quoted(label) for label in mail.labels)
        if item == b"BODYSTRUCTURE":
            return b"BODYSTRUCTURE " + structure(mail.raw)
        section = re.fullmatch(rb"BODY\.PEEK\[(.*)\]", item)
        assert section, f"the client asked for {item!r}, which can mark an email as read"
        contents = part_of(mail.raw, section[1].decode())
        return b"BODY[%s] {%d}\r\n%s" % (section[1], len(contents), contents)


def _quoted(text: bytes) -> bytes:
    return b'"' + text.replace(b"\\", b"\\\\").replace(b'"', b'\\"') + b'"'


# --- The parts of an email, cut out of its bytes ---------------------------------------


def _split(raw: bytes) -> tuple[bytes, bytes]:
    """The headers with the empty line after them, and the rest."""
    if raw.startswith(b"\r\n"):
        return raw[:2], raw[2:]
    end = raw.find(b"\r\n\r\n")
    return (raw, b"") if end == -1 else (raw[: end + 4], raw[end + 4 :])


def _head(raw: bytes) -> Message:
    return message_from_bytes(_split(raw)[0])


def _inner(raw: bytes) -> list[bytes]:
    """The parts of a multipart, each with its own headers."""
    head = _head(raw)
    boundary = head.get_boundary()
    if head.get_content_maintype() != "multipart" or not boundary:
        return []
    pieces = re.split(
        rb"(?:^|\r\n)--" + re.escape(boundary.encode()) + rb"(--)?[ \t]*(?:\r\n|$)", _split(raw)[1]
    )
    parts = []
    for place in range(2, len(pieces), 2):
        if pieces[place - 1]:  # the closing line
            break
        parts.append(pieces[place])
    return parts


def part_of(raw: bytes, section: str) -> bytes:
    if not section:
        return raw
    if section == "HEADER":
        return _split(raw)[0]
    headers_only = section.endswith(".MIME")
    for number in section.removesuffix(".MIME").split("."):
        raw = _inner(raw)[int(number) - 1]
    return _split(raw)[0 if headers_only else 1]


def structure(raw: bytes) -> bytes:
    head, inner = _head(raw), _inner(raw)
    kind, subtype = head.get_content_maintype(), head.get_content_subtype()
    if inner:
        boundary = _quoted(str(head.get_boundary()).encode())
        parts = b"".join(structure(part) for part in inner)
        return b'(%s %s ("BOUNDARY" %s) NIL NIL)' % (
            parts,
            _quoted(subtype.upper().encode()),
            boundary,
        )
    name = head.get_filename()
    parameters = b'("NAME" %s)' % _quoted(name.encode()) if name else b"NIL"
    encoding = str(head.get("Content-Transfer-Encoding") or "7bit").upper().encode()
    contents = _split(raw)[1]
    described = b"%s %s %s NIL NIL %s %d" % (
        *(_quoted(kind.upper().encode()), _quoted(subtype.upper().encode()), parameters),
        *(_quoted(encoding), len(contents)),
    )
    if kind == "message" and subtype == "rfc822":
        described += b' ("d" "s" NIL NIL NIL NIL NIL NIL NIL NIL) %s %d' % (
            structure(contents),
            contents.count(b"\r\n"),
        )
    elif kind == "text":
        described += b" %d" % contents.count(b"\r\n")
    disposition = head.get_content_disposition()
    shown = b"(%s NIL)" % _quoted(disposition.upper().encode()) if disposition else b"NIL"
    return b"(%s NIL %s NIL)" % (described, shown)
