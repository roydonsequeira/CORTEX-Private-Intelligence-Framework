"""`inbox/sync.py` against GreenMail, a mail server that this project didn't write.

It needs Java and the standalone jar, named in QUIETPOST_GREENMAIL_JAR; CI downloads it.
A recorder stands between the client and the server and keeps every byte that the client
sends, so what was asked is known apart from what the client says about itself.
"""

from __future__ import annotations

import imaplib
import os
import shutil
import socket
import subprocess
import threading
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

from quietpost.demo import generate
from quietpost.inbox.imap import Account, MailServer, SignInRefusedError
from quietpost.inbox.mbox import import_mbox, iter_mbox
from quietpost.inbox.store import InboxStore
from quietpost.inbox.sync import SyncResult, sync_mailbox
from tests.unit._fake_imap import READ_ONLY
from tests.unit.test_sync import _with_photo

NAME, PASSWORD = "me@home.example", "abcd efgh"
# Read when the module is loaded: the tests run without any QUIETPOST_ variable.
JAR = os.environ.get("QUIETPOST_GREENMAIL_JAR", "")

pytestmark = pytest.mark.skipif(not JAR, reason="needs QUIETPOST_GREENMAIL_JAR, and Java")


class Recorder:
    """Passes a connection on to the server and keeps what the client sends."""

    def __init__(self, port: int) -> None:
        self._to = port
        self.sent = b""
        self._listener = socket.create_server(("127.0.0.1", 0))
        self.port: int = self._listener.getsockname()[1]
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self) -> None:
        while True:
            try:
                client, _ = self._listener.accept()
            except OSError:
                return
            server = socket.create_connection(("127.0.0.1", self._to))
            threading.Thread(target=self._pass, args=(client, server, True), daemon=True).start()
            threading.Thread(target=self._pass, args=(server, client, False), daemon=True).start()

    def _pass(self, source: socket.socket, target: socket.socket, keep: bool) -> None:
        try:
            while data := source.recv(65_536):
                if keep:
                    self.sent += data
                target.sendall(data)
            target.shutdown(socket.SHUT_WR)
        except OSError:
            pass

    def commands(self) -> set[str]:
        """The commands sent, without their tags and arguments."""
        found = set()
        for line in self.sent.decode("latin-1").split("\r\n")[:-1]:
            _, name, *rest = line.split(" ")
            found.add(f"{name} {rest[0]}" if name == "UID" else name)
        return found

    def close(self) -> None:
        self._listener.close()


@pytest.fixture(scope="module")
def port(tmp_path_factory: pytest.TempPathFactory) -> Iterator[int]:
    """GreenMail, on a free port of this computer."""
    java = shutil.which("java")
    assert java, "QUIETPOST_GREENMAIL_JAR is set, and there is no Java to run it"
    with socket.create_server(("127.0.0.1", 0)) as free:
        chosen = int(free.getsockname()[1])
    log = tmp_path_factory.mktemp("greenmail") / "log.txt"
    options = {
        "greenmail.imap.port": chosen,
        "greenmail.imap.hostname": "127.0.0.1",
        "greenmail.users": f"me:{PASSWORD}@home.example",
        "greenmail.users.login": "email",
    }
    with open(log, "wb") as stream:
        server = subprocess.Popen(
            [java, "-Xmx512m", *(f"-D{k}={v}" for k, v in options.items()), "-jar", JAR],
            stdout=stream,
            stderr=subprocess.STDOUT,
        )
        try:
            for _ in range(150):
                try:
                    socket.create_connection(("127.0.0.1", chosen), 1).close()
                    break
                except OSError:
                    assert server.poll() is None, log.read_text(errors="replace")
                    time.sleep(0.2)
            yield chosen
        finally:
            server.kill()
            server.wait()


@pytest.fixture
def owner(port: int) -> Iterator[imaplib.IMAP4]:
    """The mailbox's owner, with a mail program that can do everything. Starts empty."""
    program = imaplib.IMAP4("127.0.0.1", port)
    program.login(NAME, PASSWORD)
    for line in program.list()[1]:
        name = line.decode().rpartition(" ")[2].strip('"')  # type: ignore[union-attr]
        if name != "INBOX":
            program.delete(f'"{name}"')
    program.select("INBOX")
    program.store("1:*", "+FLAGS", "\\Deleted")
    program.expunge()
    yield program
    program.logout()


@pytest.fixture
def recorder(port: int) -> Iterator[Recorder]:
    made = Recorder(port)
    yield made
    made.close()


@pytest.fixture
def store(tmp_path: Path) -> Iterator[InboxStore]:
    with InboxStore(tmp_path / "inbox.db") as opened:
        yield opened


def run(store: InboxStore, recorder: Recorder) -> SyncResult:
    account = Account(NAME, "localhost", recorder.port, tls=False)
    with MailServer.sign_in(account, PASSWORD) as server:
        result = sync_mailbox(store, server, account)
        server.log_out()
    # What the client says that it sent is what the recorder saw.
    assert set(server.sent) == recorder.commands()
    return result


def _state(owner: imaplib.IMAP4) -> dict[str, list[object]]:
    """Every folder with its emails and their flags, as another program sees them."""
    found: dict[str, list[object]] = {}
    for name in ("INBOX", "Sent", "Archive", "Trash"):
        owner.select(f'"{name}"', readonly=True)
        found[name] = list(owner.uid("FETCH", "1:*", "(FLAGS RFC822.SIZE INTERNALDATE)")[1])
    return found


def _fill(owner: imaplib.IMAP4, export: Path) -> int:
    """Put a made-up mailbox on the server. Returns how many emails a sync should read."""
    for name in ("Sent", "Archive", "Trash"):
        owner.create(name)
    readable = 0
    with open(export, "rb") as stream:
        for found in iter_mbox(stream):
            _, names, raw = (found.data or b"").split(b"\n", 2)
            labels = names.partition(b":")[2].decode()
            hidden = "Spam" in labels or "Trash" in labels
            folder = "Trash" if hidden else "Sent" if "Sent" in labels else "INBOX"
            flags = "(\\Seen)" if "Opened" in labels else None
            assert owner.append(folder, flags, None, raw.replace(b"\n", b"\r\n"))[0] == "OK"
            readable += not hidden
    return readable


def test_a_whole_mailbox_and_nothing_on_the_server_changes(
    owner: imaplib.IMAP4, recorder: Recorder, store: InboxStore, tmp_path: Path
) -> None:
    export, _ = generate(size=300).write(tmp_path / "takeout")
    readable = _fill(owner, export)
    owner.append("Archive", None, None, _with_photo().replace(b"\n", b"\r\n"))
    before = _state(owner)

    assert run(store, recorder) == SyncResult(folders=3, added=readable + 1)
    assert run(store, recorder) == SyncResult(folders=3)

    assert recorder.commands() <= READ_ONLY
    assert b"BODY[" not in recorder.sent
    # Flags, too: reading marked nothing as read, and "recent" is still what it was.
    assert _state(owner) == before

    with InboxStore(tmp_path / "other.db") as imported:
        import_mbox(imported, export)
        columns = ("message_id", "from_addr", "subject", "text", "attachments", "gm_labels")
        expected = {row["message_id"]: row for row in imported.iter_messages(columns)}
    photo = None
    for row in store.iter_messages(columns):
        if row["message_id"] == "<p@work.example>":
            photo = row
            continue
        other = expected[row["message_id"]]
        assert (row["from_addr"], row["subject"], row["text"]) == (
            *(other["from_addr"], other["subject"], other["text"]),
        )
        assert [name for name, _ in row["attachments"]] == [n for n, _ in other["attachments"]]
        assert ("Sent" in row["gm_labels"]) == ("Sent" in other["gm_labels"])
    assert photo is not None
    assert "Can you confirm by Friday?" in photo["text"]
    # Its 400 KB of attachments weren't asked for.
    assert b"BODY.PEEK[2.MIME]" in recorder.sent
    assert b"BODY.PEEK[2]" not in recorder.sent


def test_changes_on_the_server_are_followed(
    owner: imaplib.IMAP4, recorder: Recorder, store: InboxStore
) -> None:
    owner.create("Archive")
    raw = (
        "From: ann@work.example\r\nTo: me@home.example\r\nSubject: {0}\r\n"
        "Message-ID: <{0}@work.example>\r\n\r\ntext {0}\r\n"
    )
    for number in range(4):
        owner.append("INBOX", None, None, raw.format(number).encode())
    assert run(store, recorder).added == 4
    owner.select("INBOX")
    owner.store("1", "+FLAGS", "\\Seen")
    owner.copy("2", "Archive")
    owner.store("2:3", "+FLAGS", "\\Deleted")
    owner.expunge()
    owner.append("INBOX", None, None, raw.format(9).encode())

    assert run(store, recorder) == SyncResult(folders=2, added=2, removed=2, relabelled=1)
    rows = {r["subject"]: r["gm_labels"] for r in store.iter_messages(("subject", "gm_labels"))}
    assert rows == {
        "0": ["Inbox", "Opened"],
        "1": ["Unread"],
        "3": ["Inbox", "Unread"],
        "9": ["Inbox", "Unread"],
    }
    assert recorder.commands() <= READ_ONLY


def test_a_wrong_password(port: int, owner: imaplib.IMAP4) -> None:
    with pytest.raises(SignInRefusedError):
        MailServer.sign_in(Account(NAME, "localhost", port, tls=False), "wrong")
