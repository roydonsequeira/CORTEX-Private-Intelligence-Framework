"""The mail client (inbox/imap.py) against a server on this computer."""

from __future__ import annotations

import shutil
import ssl
import subprocess
import tracemalloc
from collections.abc import Iterator
from datetime import date
from pathlib import Path
from typing import get_args

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from quietpost.inbox import imap
from quietpost.inbox.imap import (
    Account,
    CommandRefusedError,
    ConnectionEndedError,
    Folder,
    MailServer,
    MailServerError,
    SignInRefusedError,
    label_text,
    number_set,
)
from quietpost.trust import ledger

from ._fake_imap import NAME, PASSWORD, READ_ONLY, FakeFolder, FakeImap, Mail, fake_imap

SECRET = b"Dear diary, nobody may read this"
EMAIL = b"Subject: Hello\n\n" + SECRET + b"\n"


@pytest.fixture
def fake() -> Iterator[FakeImap]:
    with fake_imap() as server:
        server.folders[b"INBOX"] = FakeFolder(
            mail={4: Mail(EMAIL), 5: Mail(EMAIL, seen=True), 9: Mail(EMAIL)}
        )
        yield server


def account(server: FakeImap) -> Account:
    return Account(NAME, "localhost", server.port, tls=False)


def sign_in(server: FakeImap, password: str = PASSWORD) -> MailServer:
    return MailServer.sign_in(account(server), password)


# --- What it sends ------------------------------------------------------------------


def test_it_has_commands_for_reading_only() -> None:
    assert set(get_args(imap.Command)) == imap.COMMANDS == READ_ONLY


def test_it_reads_a_folder(fake: FakeImap) -> None:
    with sign_in(fake) as server:
        assert server.folders() == [Folder(b"INBOX", frozenset({"\\hasnochildren"}))]
        assert server.examine(b"INBOX") == 7
        assert server.search(None) == [4, 5, 9]
        flags = {uid: fields["FLAGS"] for uid, fields in server.fetch([4, 5], ["FLAGS"])}
        assert flags == {4: [], 5: [b"\\Seen"]}
        # A range stands for whatever there is in it.
        assert [uid for uid, _ in server.fetch(range(5, 100), ["RFC822.SIZE"])] == [5, 9]
        ((_, found),) = server.fetch([9], ["BODY[]"])
        assert found["BODY[]"] == EMAIL.replace(b"\n", b"\r\n")
        server.log_out()
        assert dict(server.sent) == {
            "LOGIN": 1, "CAPABILITY": 1, "LIST": 1, "EXAMINE": 1, "UID SEARCH": 1, "UID FETCH": 3, "LOGOUT": 1,
        }  # fmt: skip
        assert server.received > len(EMAIL)
    assert b"UID FETCH 9 (UID BODY.PEEK[])" in fake.commands
    assert set(fake.names()) == READ_ONLY


def test_contents_are_only_asked_for_with_peek(fake: FakeImap) -> None:
    with sign_in(fake) as server:
        server.examine(b"INBOX")
        for item in (
            "RFC822",
            "RFC822.TEXT",
            "BODY[TEXT] BODY[]",
            "BODY[] FLAGS",
            "ENVELOPE",
            "BODY[]<0.5>",
        ):
            with pytest.raises(ValueError, match="not something to ask"):
                list(server.fetch([4], [item]))
    assert not any(b"FETCH" in command for command in fake.commands)


def test_the_first_day_is_written_in_english_whatever_the_system_speaks(fake: FakeImap) -> None:
    fake.folders[b"INBOX"].mail[4].received = date(2025, 5, 31)
    with sign_in(fake) as server:
        server.examine(b"INBOX")
        assert server.search(date(2025, 6, 1)) == [5, 9]
        assert server.search(date(2025, 5, 31)) == [4, 5, 9]
    assert b"UID SEARCH UNDELETED SINCE 1-Jun-2025" in fake.commands


@pytest.mark.parametrize("line_end", [b"\r\n", b"\n", b"\r", b"\0"])
def test_a_folders_name_cant_smuggle_a_command_in(fake: FakeImap, line_end: bytes) -> None:
    name = b"x" + line_end + b"a1 STORE 1:* +FLAGS (\\Deleted)"
    fake.folders[name] = FakeFolder()
    with sign_in(fake) as server:
        assert name in [folder.name for folder in server.folders()]
        with pytest.raises(MailServerError, match="may not send"):
            server.examine(name)
    assert not any(b"STORE" in command for command in fake.commands)


def test_names_and_passwords_are_quoted(fake: FakeImap) -> None:
    fake.password = 'a"b\\c d'
    odd = b'Work "2026" \\ old'
    fake.folders[odd] = FakeFolder(validity=12)
    with sign_in(fake, 'a"b\\c d') as server:
        assert odd in [folder.name for folder in server.folders()]
        assert server.examine(odd) == 12


def test_a_command_that_is_too_long_isnt_sent(fake: FakeImap) -> None:
    with sign_in(fake) as server:
        server.examine(b"INBOX")
        with pytest.raises(MailServerError, match="may not send"):
            list(server.fetch(list(range(1, 10_000, 2)), ["FLAGS"]))


def test_a_server_that_wants_to_be_asked_says_which_folder_is_the_sent_one(fake: FakeImap) -> None:
    fake.capabilities += b" SPECIAL-USE LIST-EXTENDED"
    with sign_in(fake) as server:
        server.folders()
    assert b'LIST "" "*" RETURN (SPECIAL-USE)' in fake.commands


@settings(deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(st.sets(st.integers(1, 60), min_size=1))
def test_a_number_set_names_each_number_once(uids: set[int]) -> None:
    named: list[int] = []
    for run in number_set(uids).decode().split(","):
        low, _, high = run.partition(":")
        named += range(int(low), int(high or low) + 1)
    assert named == sorted(uids)


# --- Signing in ---------------------------------------------------------------------


def test_a_wrong_password_is_told_apart(fake: FakeImap) -> None:
    with pytest.raises(SignInRefusedError, match="Invalid credentials") as refused:
        sign_in(fake, "wrong-password")
    assert "wrong-password" not in str(refused.value)


def test_a_password_that_cant_be_sent_isnt(fake: FakeImap) -> None:
    with pytest.raises(MailServerError, match="outside ASCII") as refused:
        sign_in(fake, "geheim-ü-42")
    assert "geheim" not in str(refused.value)
    assert fake.commands == []


@pytest.mark.parametrize(
    "greeting", [b"* BYE too many connections", b"* PREAUTH hello", b"220 smtp ready"]
)
def test_a_server_that_doesnt_greet_gets_no_password(fake: FakeImap, greeting: bytes) -> None:
    fake.greeting = greeting
    with pytest.raises(MailServerError, match="doesn't take connections now"):
        sign_in(fake)
    assert fake.commands == []


def test_what_a_server_says_cant_act_on_the_terminal(fake: FakeImap) -> None:
    fake.greeting = b"* BYE \x1b[2Jgone" + b"x" * 5_000
    with pytest.raises(MailServerError) as refused:
        sign_in(fake)
    assert "\x1b" not in str(refused.value)
    assert len(str(refused.value)) < 300


def test_nobody_there() -> None:
    with fake_imap() as gone:
        port = gone.port
    with pytest.raises(MailServerError, match="Can't reach localhost"):
        MailServer.sign_in(Account(NAME, "localhost", port, tls=False), PASSWORD)


def test_without_encryption_only_to_this_computer(
    fake: FakeImap, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ._fake_internet import FakeInternet

    internet = FakeInternet()
    internet.names = {"mail.example": ["93.184.215.14"], "nas": ["192.168.7.4"]}
    internet.install(monkeypatch)
    for host in ("mail.example", "nas"):
        internet.host(internet.names[host][0], 143, fake.port)  # type: ignore[index]
        with pytest.raises(MailServerError, match="has to be encrypted"):
            MailServer.sign_in(Account(NAME, host, 143, tls=False), PASSWORD)
    assert internet.connected == []
    assert fake.connections == 0
    assert [entry.connection.allowed for entry in ledger.current().entries(9)] == [False, False]


# --- Encryption ---------------------------------------------------------------------


@pytest.fixture(scope="module")
def certificates(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """An authority made for this run, and certificates for "localhost" and another name."""
    openssl = shutil.which("openssl")
    if not openssl:
        pytest.skip("needs openssl to make certificates")
    folder = tmp_path_factory.mktemp("certificates")

    def run(*arguments: str) -> None:
        subprocess.run([openssl, *arguments], cwd=folder, check=True, capture_output=True)

    new = ("req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2")
    run(*new, "-keyout", "ca.key", "-out", "ca.pem", "-subj", "/CN=Test authority",
        "-addext", "basicConstraints=critical,CA:TRUE", "-addext", "keyUsage=critical,keyCertSign")  # fmt: skip
    for file, name in (("good", "localhost"), ("other", "elsewhere.example")):
        run(*new, "-keyout", f"{file}.key", "-out", f"{file}.pem", "-subj", f"/CN={name}",
            "-CA", "ca.pem", "-CAkey", "ca.key", "-addext", f"subjectAltName=DNS:{name}",
            "-addext", "basicConstraints=critical,CA:FALSE",
            "-addext", "authorityKeyIdentifier=keyid")  # fmt: skip
    return folder


def _server_side(certificates: Path, name: str) -> ssl.SSLContext:
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(certificates / f"{name}.pem", certificates / f"{name}.key")
    return context


def test_an_encrypted_connection_to_the_right_server(certificates: Path) -> None:
    trusting = ssl.create_default_context(cafile=str(certificates / "ca.pem"))
    with fake_imap(tls=_server_side(certificates, "good")) as fake:
        fake.folders[b"INBOX"] = FakeFolder()
        with MailServer.sign_in(
            Account(NAME, "localhost", fake.port), PASSWORD, trusting
        ) as server:
            assert server.examine(b"INBOX") == 7


@pytest.mark.parametrize(("name", "trusted"), [("other", True), ("good", False)])
def test_a_server_that_cant_prove_its_name_gets_no_password(
    certificates: Path, name: str, trusted: bool
) -> None:
    """The certificate of another server, and one from an authority nobody knows."""
    context = ssl.create_default_context(cafile=str(certificates / "ca.pem")) if trusted else None
    with fake_imap(tls=_server_side(certificates, name)) as fake:
        with pytest.raises(MailServerError, match="can't show that it is localhost.*wasn't sent"):
            MailServer.sign_in(Account(NAME, "localhost", fake.port), PASSWORD, context)
        assert fake.commands == []


def test_a_server_without_encryption_gets_no_password(fake: FakeImap) -> None:
    with pytest.raises(MailServerError, match="doesn't begin an encrypted connection.*wasn't sent"):
        MailServer.sign_in(Account(NAME, "localhost", fake.port), PASSWORD)
    assert not any(b"LOGIN" in command for command in fake.commands)


# --- What it makes of the answers ----------------------------------------------------


def _answering(fake: FakeImap, to: bytes, answer: bytes) -> None:
    fake.rewrite = lambda command, usual: answer if command.startswith(to) else usual


FETCHED = b"* 1 FETCH (UID 4 FLAGS (\\Seen))\r\n"


@pytest.mark.parametrize(
    "answer",
    [
        b"* 1 FETCH (UID 4 FLAGS (" + SECRET + b"\r\nTAG OK done\r\n",
        b"* 1 FETCH (UID 4)) " + SECRET + b"\r\nTAG OK done\r\n",
        b'* 1 FETCH (UID 4 FLAGS "' + SECRET + b"\r\nTAG OK done\r\n",
        SECRET + b"\r\nTAG OK done\r\n",
        b"+ go on, " + SECRET + b"\r\n",
        b"* 1 FETCH (UID 4 FLAGS " + b"{0}\r\n" * 2_100 + b")\r\nTAG OK done\r\n",
    ],
)
def test_an_answer_that_makes_no_sense_ends_it_without_quoting_mail(
    fake: FakeImap, answer: bytes
) -> None:
    _answering(fake, b"UID FETCH", answer)
    with sign_in(fake) as server:
        server.examine(b"INBOX")
        with pytest.raises(MailServerError, match="isn't one that a mail server gives") as raised:
            list(server.fetch([4], ["FLAGS"]))
    assert "diary" not in str(raised.value)


def test_answers_about_other_emails_are_passed_over(fake: FakeImap) -> None:
    """A server also tells of what changes meanwhile, and of emails without their number."""
    other = b"* 5 EXISTS\r\n* 2 EXPUNGE\r\n* OK still here\r\n* 3 FETCH (FLAGS ())\r\n* 3 FETCH (UID 77 FLAGS ())\r\n"
    _answering(
        fake,
        b"UID FETCH",
        other + FETCHED + b"* 3 FETCH NIL\r\n* 9 FETCH (UID x)\r\nTAG OK done\r\n",
    )
    with sign_in(fake) as server:
        server.examine(b"INBOX")
        assert list(server.fetch([4], ["FLAGS"])) == [(4, {"UID": b"4", "FLAGS": [b"\\Seen"]})]


def test_what_came_before_a_refusal_is_kept(fake: FakeImap) -> None:
    _answering(
        fake, b"UID FETCH", FETCHED + b"TAG NO Some messages could not be FETCHed (Failure)\r\n"
    )
    found = []
    with sign_in(fake) as server:
        server.examine(b"INBOX")
        with pytest.raises(CommandRefusedError):
            for uid, _ in server.fetch([4], ["FLAGS"]):
                found.append(uid)
        # The connection is as good as before.
        assert server.search(None) == [4, 5, 9]
    assert found == [4]


@pytest.mark.parametrize("cut", [0, 5, len(FETCHED), len(FETCHED) + 6])
def test_a_connection_that_breaks_says_so(fake: FakeImap, cut: int) -> None:
    whole = FETCHED + b"TAG OK done\r\n"
    fake.rewrite = lambda command, usual: whole[:cut] if b"FETCH" in command else usual
    fake.hang_up = lambda command: command == b"NOOP"
    with sign_in(fake) as server:
        server.examine(b"INBOX")
        server._socket.settimeout(0.3)
        with pytest.raises(ConnectionEndedError, match="didn't answer in time|broke"):
            list(server.fetch([4], ["FLAGS"]))


def test_a_server_that_hangs_up_mid_email(fake: FakeImap) -> None:
    fake.hang_up = lambda command: b"FETCH" in command
    with sign_in(fake) as server:
        server.examine(b"INBOX")
        with pytest.raises(ConnectionEndedError):
            list(server.fetch([4], ["BODY[]"]))
    _answering(fake, b"UID FETCH", b"* BYE Session expired\r\n")
    fake.hang_up = lambda command: False
    with sign_in(fake) as server:
        server.examine(b"INBOX")
        with pytest.raises(ConnectionEndedError, match="Session expired"):
            list(server.fetch([4], ["BODY[]"]))


def test_contents_over_the_limit_are_read_past(
    fake: FakeImap, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A server can be wrong about the size of an email."""
    monkeypatch.setattr(imap, "_MAX_LITERAL", 40)
    monkeypatch.setattr(imap, "_BLOCK", 7)
    fake.folders[b"INBOX"].mail[9].raw = b"short"
    with sign_in(fake) as server:
        server.examine(b"INBOX")
        found = {uid: fields["BODY[]"] for uid, fields in server.fetch([4, 9], ["BODY[]"])}
        assert found == {4: None, 9: b"short"}
        assert server.search(None) == [4, 5, 9]


def test_contents_over_the_limit_arent_kept_in_memory() -> None:
    class Endless:
        def read(self, size: int) -> bytes:
            return bytes(size)

    server = MailServer.__new__(MailServer)
    server._file, server.received = Endless(), 0  # type: ignore[assignment]
    size = 4 * imap._MAX_LITERAL
    tracemalloc.start()
    try:
        assert server._read_literal(size) is None
        assert tracemalloc.get_traced_memory()[1] < 8 * imap._BLOCK
    finally:
        tracemalloc.stop()
    assert server.received == size


def test_a_line_without_end_is_refused(fake: FakeImap, monkeypatch: pytest.MonkeyPatch) -> None:
    with sign_in(fake) as server:
        server.examine(b"INBOX")
        monkeypatch.setattr(imap, "_MAX_LINE", 64)
        _answering(fake, b"UID SEARCH", b"* SEARCH" + b" 1" * 100 + b"\r\nTAG OK done\r\n")
        with pytest.raises(MailServerError, match="isn't one that a mail server gives"):
            server.search(None)


def test_a_folder_without_lasting_numbers_is_refused(fake: FakeImap) -> None:
    _answering(fake, b"EXAMINE", b"* 3 EXISTS\r\nTAG OK [READ-ONLY] opened\r\n")
    with sign_in(fake) as server, pytest.raises(MailServerError, match="no lasting numbers"):
        server.examine(b"INBOX")


def test_nesting_costs_no_recursion() -> None:
    deep = b"(" * 50_000 + b")" * 50_000
    found = imap._values([deep])
    assert len(found) == 1


@pytest.mark.parametrize(
    ("pieces", "values"),
    [
        ([b'(a "b \\" \\\\ c" NIL "NIL" ())'], [[b"a", b'b " \\ c', None, b"NIL", []]]),
        ([b"(BODY[1.MIME] ", b"x(", b" UID 5)"], [[b"BODY[1.MIME]", b"x(", b"UID", b"5"]]),
        ([b'(\\Seen) "/" "a{3}b"'], [[b"\\Seen"], b"/", b"a{3}b"]),
        ([b""], []),
    ],
)
def test_strings_and_lists(pieces: list[bytes | None], values: list[object]) -> None:
    assert imap._values(pieces) == values


# --- Names --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "text"),
    [
        (b"Receipts", "Receipts"),
        (b"R&AOk-sum&AOk-s", "Résumés"),
        (b"Tom &- Jerry", "Tom & Jerry"),
        (b"&ZeVnLIqe-", "日本語"),
        (b"&2D3eAA-", "\N{GRINNING FACE}"),
        # Not that encoding, so it stays as it came.
        (b"a &!!- b", "a &!!- b"),
        (b"AT&T", "AT&T"),
        ("Café".encode(), "Café"),
    ],
)
def test_a_labels_letters(raw: bytes, text: str) -> None:
    assert label_text(raw) == text


@pytest.mark.parametrize(
    "of",
    [
        Account("me@gmail.com", "imap.gmail.com"),
        Account("a+b/c:d@x@y", "mail.example", 1993),
        Account("me", "::1", 143, tls=False),
    ],
)
def test_an_account_is_found_again_in_a_folders_name(of: Account) -> None:
    for folder in (b"INBOX", b"[Gmail]/All Mail", b"a/b?c#d%\xff"):
        assert Account.of(of.folder_url(folder)) == of
    assert of.folder_url(b"a/b") != of.folder_url(b"a%2Fb")


@pytest.mark.parametrize(
    "path", ["C:\\mail\\a.mbox", "/home/me/imaps/a.mbox", "imaps:///x", "https://a@b/c"]
)
def test_a_files_path_is_no_account(path: str) -> None:
    assert Account.of(path) is None


def test_gmail_is_told_by_its_server() -> None:
    assert Account("me@work.example", "imap.gmail.com").is_gmail
    assert not Account("me@gmail.com", "imap.gmail.com.evil.example").is_gmail
