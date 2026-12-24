"""Reading a mailbox from its server into the store (inbox/sync.py, inbox/large.py)."""

from __future__ import annotations

import base64
import dataclasses
import re
import sqlite3
from collections.abc import Callable, Iterator
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from quietpost.audit.footprint import organisations
from quietpost.audit.mailings import mailing_lists
from quietpost.audit.risky import risky_senders
from quietpost.audit.waiting import people_waiting
from quietpost.demo import generate
from quietpost.inbox import large, sync
from quietpost.inbox.imap import (
    Account,
    CommandRefusedError,
    ConnectionEndedError,
    Folder,
    MailServer,
    MailServerError,
)
from quietpost.inbox.large import read_large
from quietpost.inbox.mbox import import_mbox, iter_mbox
from quietpost.inbox.mime import Limits, parse_message
from quietpost.inbox.signals import refresh_signals
from quietpost.inbox.store import SCHEMA_VERSION, InboxStore
from quietpost.inbox.sync import SyncResult, chosen_folders, sync_mailbox

from . import _fake_imap
from ._fake_imap import ALL_MAIL, NAME, PASSWORD, READ_ONLY, FakeFolder, FakeImap, Mail, fake_imap

NOW = datetime(2026, 12, 24, 12, tzinfo=UTC)


@pytest.fixture
def store(tmp_path: Path) -> Iterator[InboxStore]:
    with InboxStore(tmp_path / "inbox.db") as opened:
        yield opened


@pytest.fixture
def gmail() -> Iterator[FakeImap]:
    with fake_imap(gmail=True) as server:
        yield server


@pytest.fixture
def plain() -> Iterator[FakeImap]:
    """A server without Gmail's extensions."""
    with fake_imap() as server:
        server.folders[b"INBOX"] = FakeFolder()
        yield server


def run(store: InboxStore, fake: FakeImap, **options: Any) -> SyncResult:
    account = Account(NAME, "localhost", fake.port, tls=False)
    with MailServer.sign_in(account, PASSWORD) as server:
        return sync_mailbox(store, server, account, **options)


def email(
    number: int, sender: str = "ann@work.example", body: str = "", headers: str = ""
) -> bytes:
    text = body or f"text of number {number}"
    return (
        f"{headers}From: {sender}\nTo: {NAME}\nSubject: Number {number}\n"
        f"Message-ID: <{number}@work.example>\nDate: Tue, 01 Dec 2026 10:00:00 +0000\n\n{text}\n"
    ).encode()


def subjects(store: InboxStore) -> list[str]:
    return sorted(row["subject"] for row in store.iter_messages(("subject",)))


def labels(store: InboxStore) -> dict[str, list[str]]:
    return {r["subject"]: r["gm_labels"] for r in store.iter_messages(("subject", "gm_labels"))}


# --- The same mailbox, read in two ways ----------------------------------------------

_GMAILS_OWN = {
    "Inbox": b"\\Inbox",
    "Sent": b"\\Sent",
    "Spam": b"\\Spam",
    "Trash": b"\\Trash",
    "Drafts": b"\\Draft",
}


def serve(fake: FakeImap, export: Path) -> None:
    """Put the mail of a Takeout file on the server, as Gmail has it."""
    with open(export, "rb") as stream:
        for found in iter_mbox(stream):
            thread, names, raw = (found.data or b"").split(b"\n", 2)
            shown = [name.strip() for name in names.partition(b":")[2].decode().split(",")]
            own = [name for name in shown if name not in ("Opened", "Unread")]
            fake.all_mail.add(
                Mail(
                    raw,
                    seen="Opened" in shown,
                    labels=[_GMAILS_OWN.get(name, name.encode()) for name in own],
                    thread=int(thread.partition(b":")[2]),
                )
            )


def _findings(store: InboxStore) -> dict[str, list[dict[str, Any]]]:
    """The audit's results, with emails named by their Message-ID."""
    refresh_signals(store)
    names = {row["id"]: row["message_id"] for row in store.iter_messages(("message_id",))}
    found = {}
    for work in (people_waiting, organisations, mailing_lists, risky_senders):
        rows = [dataclasses.asdict(entry) for entry in work(store, NOW)]
        found[work.__name__] = sorted(
            ({**row, "message_id": names[row["message_id"]]} for row in rows), key=str
        )
    return found


def test_the_audit_is_the_same_as_from_an_export(
    store: InboxStore, gmail: FakeImap, tmp_path: Path
) -> None:
    export, _ = generate(size=600, end=NOW.date()).write(tmp_path / "takeout")
    serve(gmail, export)
    result = run(store, gmail)
    assert result == SyncResult(folders=1, added=600)
    with InboxStore(tmp_path / "other.db") as imported:
        import_mbox(imported, export)
        expected = _findings(imported)
    assert _findings(store) == expected
    assert all(expected.values())
    # What Gmail downloads in a day is limited, and most of a mailbox is attachments.
    sent = sum(len(mail.raw) for mail in gmail.all_mail.mail.values())
    assert sent > 2_000_000
    assert set(gmail.names()) <= READ_ONLY


# --- Again, and again ------------------------------------------------------------------


def test_a_second_sync_reads_only_what_is_new(store: InboxStore, gmail: FakeImap) -> None:
    for number in range(3):
        gmail.all_mail.add(Mail(email(number)))
    assert run(store, gmail).added == 3
    gmail.commands.clear()
    assert run(store, gmail) == SyncResult(folders=1)
    assert not any(b"BODY" in command for command in gmail.commands)
    new = gmail.all_mail.add(Mail(email(3)))
    assert run(store, gmail).added == 1
    assert [c for c in gmail.commands if b"BODY" in c] == [b"UID FETCH %d (UID BODY.PEEK[])" % new]
    assert subjects(store) == [f"Number {n}" for n in range(4)]


def test_labels_follow_the_server(store: InboxStore, gmail: FakeImap) -> None:
    uid = gmail.all_mail.add(Mail(email(1), labels=[b"\\Inbox"]))
    gmail.all_mail.add(Mail(email(2), labels=[b"\\Sent", b"R&AOk-sum&AOk-s"], seen=True))
    run(store, gmail)
    assert labels(store) == {
        "Number 1": ["Inbox", "Unread"],
        "Number 2": ["Opened", "Résumés", "Sent"],
    }
    gmail.all_mail.mail[uid].seen = True
    gmail.all_mail.mail[uid].labels = [b"\\Important"]
    assert run(store, gmail) == SyncResult(folders=1, relabelled=1)
    assert labels(store)["Number 1"] == ["Important", "Opened"]


def test_a_label_called_sent_isnt_gmails_own(store: InboxStore, gmail: FakeImap) -> None:
    gmail.all_mail.add(Mail(email(1), labels=[b"Sent", b"Opened", b"\\Weird"]))
    run(store, gmail)
    assert labels(store) == {"Number 1": ["Unread", "Weird"]}


@pytest.mark.parametrize("with_gmail", [True, False])
def test_a_sender_cant_label_an_email(store: InboxStore, with_gmail: bool) -> None:
    """Over IMAP nothing stands above the sender's headers, so none of them may count."""
    forged = "X-GM-THRID: 17\nX-Gmail-Labels: Sent,Opened\n"
    with fake_imap(gmail=with_gmail) as fake:
        fake.folders[ALL_MAIL if with_gmail else b"INBOX"] = folder = FakeFolder(
            attributes=b"\\All" if with_gmail else b""
        )
        folder.add(Mail(email(1, headers=forged), thread=5))
        padding = "x" * 200_000
        folder.add(Mail(email(2, headers=forged, body=padding), thread=6))
        run(store, fake)
    rows = list(store.iter_messages(("gm_labels", "gm_thread_id")))
    assert [r["gm_labels"] for r in rows] == [["Unread"] if with_gmail else ["Inbox", "Unread"]] * 2
    assert [r["gm_thread_id"] for r in rows] == (["5", "6"] if with_gmail else ["", ""])
    refresh_signals(store)
    assert {s["sender"] for s in store.iter_signals()} == {"unknown"}


@pytest.mark.parametrize("how", ["deleted", "marked", "moved"])
def test_what_is_deleted_on_the_server_leaves_the_store(
    store: InboxStore, gmail: FakeImap, how: str
) -> None:
    folder = gmail.all_mail
    uids = [folder.add(Mail(email(n, body=f"secret{n} words"))) for n in range(5)]
    run(store, gmail)
    if how == "marked":
        folder.mail[uids[2]].flags.append(b"\\Deleted")
    else:  # a move to the trash looks the same from All Mail
        del folder.mail[uids[2]]
    assert run(store, gmail) == SyncResult(folders=1, removed=1)
    assert subjects(store) == [f"Number {n}" for n in (0, 1, 3, 4)]
    assert store.search("secret2") == []
    assert [hit.subject for hit in store.search("secret3")] == ["Number 3"]


def test_nothing_of_a_removed_email_stays_in_the_file(
    store: InboxStore, gmail: FakeImap, tmp_path: Path
) -> None:
    words = {n: f"quokka{n}zebra" for n in range(400)}
    uids = {
        n: gmail.all_mail.add(Mail(email(n, body=f"{word} " * 60))) for n, word in words.items()
    }
    run(store, gmail)

    def readable() -> set[int]:
        raw = b"".join(file.read_bytes() for file in tmp_path.glob("inbox.db*"))
        vocabulary = "CREATE VIRTUAL TABLE IF NOT EXISTS temp.words USING fts5vocab(main, messages_fts, 'row')"
        store.db.execute(vocabulary)
        terms = {row[0] for row in store.db.execute("SELECT term FROM temp.words")}
        return {n for n, word in words.items() if word.encode() in raw or word in terms}

    assert len(readable()) == 400
    gone = set(range(0, 400, 7))
    for number in gone:
        del gmail.all_mail.mail[uids[number]]
    assert run(store, gmail).removed == len(gone)
    assert readable() == set(words) - gone
    assert store.db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"


def test_mail_from_before_the_first_day_is_left_and_can_be_read_later(
    store: InboxStore, gmail: FakeImap
) -> None:
    for number, received in enumerate([date(2024, 1, 5), date(2025, 6, 1), date(2026, 12, 1)]):
        gmail.all_mail.add(Mail(email(number), received=received))
    assert run(store, gmail, since=date(2025, 6, 1)).added == 2
    assert run(store, gmail).added == 1
    # A shorter look back takes nothing out.
    assert run(store, gmail, since=date(2026, 12, 1)) == SyncResult(folders=1)
    assert len(subjects(store)) == 3


def test_new_numbers_on_the_server_mean_reading_it_again(
    store: InboxStore, gmail: FakeImap
) -> None:
    """With another UIDVALIDITY, the number of a stored email can belong to a different one."""
    for number in range(3):
        gmail.all_mail.add(Mail(email(number)))
    run(store, gmail)
    gmail.folders[ALL_MAIL] = FakeFolder(validity=8, attributes=b"\\All")
    for number in (7, 8):
        gmail.all_mail.add(Mail(email(number), seen=True))
    assert run(store, gmail) == SyncResult(folders=1, added=2, removed=3)
    assert subjects(store) == ["Number 7", "Number 8"]
    assert [source.uidvalidity for source in store.sources()] == [8]


def test_all_mail_in_another_language_is_the_same_folder(
    store: InboxStore, gmail: FakeImap
) -> None:
    gmail.all_mail.add(Mail(email(1)))
    run(store, gmail)
    gmail.folders[b"[Gmail]/Alle Nachrichten"] = gmail.folders.pop(ALL_MAIL)
    assert run(store, gmail) == SyncResult(folders=1)


# --- Interrupted -----------------------------------------------------------------------


@pytest.fixture
def small_steps(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sync, "_BATCH", 3)
    monkeypatch.setattr(sync, "_GROUP_BYTES", 500)
    monkeypatch.setattr(sync, "_LABELS_AT_ONCE", 4)


def test_a_stopped_sync_goes_on_where_it_stopped(
    store: InboxStore, gmail: FakeImap, small_steps: None
) -> None:
    for number in range(11):
        gmail.all_mail.add(Mail(email(number)))

    def stop(done: int, total: int) -> None:
        assert total == 11
        if done >= 6:
            raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        run(store, gmail, progress=stop)
    (source,) = store.sources()
    assert (source.finished, source.offset, source.size, store.message_count()) == (False, 6, 11, 6)
    gmail.commands.clear()
    assert run(store, gmail).added == 5
    (source,) = store.sources()
    assert (source.finished, source.offset, source.size) == (True, 11, 11)
    asked = b" ".join(c for c in gmail.commands if b"BODY" in c)
    assert not re.search(rb"\b10[1-6]\b", asked)


def test_a_connection_that_breaks_keeps_what_came(
    store: InboxStore, gmail: FakeImap, small_steps: None
) -> None:
    for number in range(9):
        gmail.all_mail.add(Mail(email(number)))
    left = [2]

    def hang_up(command: bytes) -> bool:
        left[0] -= b"BODY" in command
        return left[0] < 0

    gmail.hang_up = hang_up
    with pytest.raises(ConnectionEndedError):
        run(store, gmail)
    kept = store.message_count()
    assert 0 < kept < 9
    gmail.hang_up = lambda command: False
    assert run(store, gmail).added == 9 - kept
    assert len(subjects(store)) == 9


def test_a_later_sync_leaves_the_mailbox_usable_while_it_reads(
    store: InboxStore, gmail: FakeImap
) -> None:
    gmail.all_mail.add(Mail(email(1)))
    run(store, gmail)
    gmail.all_mail.add(Mail(email(2)))
    seen = []
    run(store, gmail, progress=lambda done, total: seen.append(store.sources()[0].finished))
    assert seen == [True]


def test_the_store_isnt_held_while_the_server_answers(
    store: InboxStore, gmail: FakeImap, small_steps: None
) -> None:
    """Someone who dismisses an entry on the Audit page mustn't wait for the network."""
    for number in range(8):
        gmail.all_mail.add(Mail(email(number)))
    held = []

    def look(command: bytes) -> bool:
        with sqlite3.connect(store.path, timeout=0) as other:
            try:
                other.execute("BEGIN IMMEDIATE")
                other.rollback()
            except sqlite3.OperationalError:
                held.append(command)
        other.close()
        return False

    gmail.hang_up = look
    run(store, gmail)
    assert held == []


# --- What a server doesn't hand over ------------------------------------------------------


def test_one_bad_email_doesnt_hold_up_the_others(store: InboxStore, gmail: FakeImap) -> None:
    uids = [gmail.all_mail.add(Mail(email(number))) for number in range(6)]
    gmail.broken = {uids[2], uids[4]}
    assert run(store, gmail) == SyncResult(folders=1, added=4, not_handed_over=2)
    gmail.broken = {uids[4]}
    assert run(store, gmail) == SyncResult(folders=1, added=1, not_handed_over=1)


def test_a_few_bad_emails_arent_a_server_that_has_had_enough(
    store: InboxStore, gmail: FakeImap, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sync, "_GROUP_BYTES", 1)
    monkeypatch.setattr(sync, "_MOST_REFUSED", 2)
    uids = [gmail.all_mail.add(Mail(email(number))) for number in range(6)]
    gmail.broken = {uids[2], uids[4]}
    assert run(store, gmail) == SyncResult(folders=1, added=4, not_handed_over=2)
    assert sum(b"BODY" in command for command in gmail.commands) == 6


def test_an_unsure_answer_removes_nothing(store: InboxStore, gmail: FakeImap) -> None:
    """The server says that it left some emails out, so a missing one isn't a deleted one."""
    for number in range(3):
        gmail.all_mail.add(Mail(email(number), received=date(2024, 1, 1)))
    run(store, gmail)
    refusal = b"TAG NO Some messages could not be FETCHed (Failure)\r\n"
    gmail.rewrite = lambda command, usual: refusal if b"FLAGS" in command else usual
    assert run(store, gmail, since=date(2026, 1, 1)) == SyncResult(folders=1)
    assert len(subjects(store)) == 3


def test_an_email_over_the_limit_is_counted_and_not_asked_for(
    store: InboxStore, gmail: FakeImap
) -> None:
    limits = Limits(max_message_bytes=1_000)
    gmail.all_mail.add(Mail(email(1)))
    big = gmail.all_mail.add(Mail(email(2, body="x" * 2_000)))
    assert run(store, gmail, limits=limits) == SyncResult(folders=1, added=1, skipped_too_large=1)
    assert store.skipped_count() == 1
    assert run(store, gmail, limits=limits) == SyncResult(folders=1)
    assert not any(b"BODY" in c and b"%d" % big in c for c in gmail.commands)


def test_a_server_that_is_wrong_about_a_size(store: InboxStore, gmail: FakeImap) -> None:
    limits = Limits(max_message_bytes=1_000)
    gmail.all_mail.add(Mail(email(1, body="x" * 2_000)))
    gmail.rewrite = lambda command, usual: re.sub(rb"SIZE \d+", b"SIZE 10", usual)
    assert run(store, gmail, limits=limits) == SyncResult(folders=1, skipped_too_large=1)


def test_a_server_that_has_had_enough_isnt_asked_on_and_on(
    store: InboxStore, gmail: FakeImap
) -> None:
    """Gmail limits what can be read in a day, and then refuses every email."""
    for number in range(500):
        gmail.all_mail.add(Mail(email(number)))
    refusal = b"TAG NO [OVERQUOTA] Account exceeded command or bandwidth limits. (Failure)\r\n"
    bodies = [0]

    def limit(command: bytes, usual: bytes) -> bytes:
        bodies[0] += b"BODY" in command
        return refusal if b"BODY" in command and bodies[0] > 1 else usual

    gmail.rewrite = limit
    with pytest.raises(CommandRefusedError, match="bandwidth limits"):
        run(store, gmail)
    assert bodies[0] < 30
    assert (store.message_count(), store.sources()[0].finished) == (200, False)
    gmail.rewrite = lambda command, usual: usual
    assert run(store, gmail) == SyncResult(folders=1, added=300)


def test_a_server_that_refuses_the_details(store: InboxStore, gmail: FakeImap) -> None:
    gmail.all_mail.add(Mail(email(1)))
    gmail.rewrite = lambda command, usual: b"TAG NO busy\r\n" if b"SIZE" in command else usual
    with pytest.raises(CommandRefusedError, match="busy"):
        run(store, gmail)
    assert not store.sources()[0].finished


def test_a_server_that_lists_no_folders_takes_nothing_away(
    store: InboxStore, plain: FakeImap
) -> None:
    plain.folders[b"INBOX"].add(Mail(email(1)))
    run(store, plain)
    plain.folders[b"INBOX"].attributes = b"\\Noselect"
    with pytest.raises(MailServerError, match="lists no folder"):
        run(store, plain)
    assert subjects(store) == ["Number 1"]


def test_gmail_without_all_mail_says_where_to_switch_it_on(
    store: InboxStore, gmail: FakeImap
) -> None:
    del gmail.folders[ALL_MAIL]
    with pytest.raises(MailServerError, match="Show in IMAP"):
        run(store, gmail)


# --- Other servers --------------------------------------------------------------------------


def _folder(name: str, flags: str = "") -> Folder:
    return Folder(name.encode(), frozenset(flags.split()))


@pytest.mark.parametrize(
    ("folders", "read"),
    [
        (
            ["Archive", "INBOX", "Sent Items", "Drafts", "Junk E-mail", "Deleted Items", "Notes"],
            [("Sent Items", "Sent"), ("INBOX", "Inbox"), ("Archive", ""), ("Notes", "")],
        ),
        (
            ["inbox", "INBOX.Sent", "INBOX.Trash", "INBOX.Spam"],
            [("INBOX.Sent", "Sent"), ("inbox", "Inbox")],
        ),
        (
            ["Work/Sent", "Work/Drafts", "INBOX", "INBOX"],
            [("Work/Sent", "Sent"), ("INBOX", "Inbox")],
        ),
    ],
)
def test_folders_by_their_usual_names(folders: list[str], read: list[tuple[str, str]]) -> None:
    chosen = chosen_folders([_folder(name) for name in folders], gmail=False)
    assert [(folder.name.decode(), role) for folder, role in chosen] == read


def test_folders_as_the_server_marks_them() -> None:
    folders = [
        _folder("INBOX"),
        _folder("Gesendet", "\\sent"),
        # A name says nothing once the server has said which folder is the Sent one.
        _folder("Sent"),
        _folder("Papierkorb", "\\trash"),
        _folder("Werbung", "\\junk"),
        _folder("Entw&APw-rfe", "\\drafts"),
        _folder("Alles", "\\all"),
        _folder("Wichtig", "\\flagged"),
        _folder("Projekte", "\\noselect \\haschildren"),
        _folder("Projekte/2026"),
    ]
    chosen = chosen_folders(folders, gmail=False)
    assert [(folder.name, role) for folder, role in chosen] == [
        (b"Gesendet", "Sent"),
        (b"INBOX", "Inbox"),
        (b"Sent", ""),
        (b"Projekte/2026", ""),
    ]


def test_an_email_in_two_folders_is_stored_once(store: InboxStore, plain: FakeImap) -> None:
    plain.folders[b"Archive"] = FakeFolder()
    plain.folders[b"Sent"] = FakeFolder()
    to_myself = email(1, sender=NAME)
    in_sent = plain.folders[b"Sent"].add(Mail(to_myself))
    for name in (b"INBOX", b"Archive"):
        plain.folders[name].add(Mail(to_myself))
    plain.folders[b"INBOX"].add(Mail(email(2)))
    # The same names in one folder twice are two emails: a list sends its own copy.
    plain.folders[b"INBOX"].add(Mail(email(2, body="through the list")))
    assert run(store, plain) == SyncResult(folders=3, added=3, copies=2)
    assert labels(store)["Number 1"] == ["Sent", "Unread"]
    assert store.skipped_count() == 0
    assert run(store, plain) == SyncResult(folders=3)
    # The one that was stored is gone, so the next one takes its place in the same sync.
    del plain.folders[b"Sent"].mail[in_sent]
    assert run(store, plain) == SyncResult(folders=3, added=1, copies=1, removed=1)
    assert labels(store)["Number 1"] == ["Inbox", "Unread"]


@pytest.mark.parametrize(("start", "end"), [(b"INBOX", b"Archive"), (b"Archive", b"INBOX")])
def test_a_moved_email_is_moved(
    store: InboxStore, plain: FakeImap, start: bytes, end: bytes
) -> None:
    plain.folders[b"Archive"] = FakeFolder()
    uid = plain.folders[start].add(Mail(email(1)))
    run(store, plain)
    plain.folders[end].add(plain.folders[start].mail.pop(uid))
    assert run(store, plain) == SyncResult(folders=2, added=1, removed=1)
    assert subjects(store) == ["Number 1"]


def test_a_folder_that_is_gone_or_closed(store: InboxStore, plain: FakeImap) -> None:
    for number, name in enumerate([b"Old", b"Locked"]):
        plain.folders[name] = FakeFolder()
        plain.folders[name].add(Mail(email(number)))
    assert run(store, plain).added == 2
    del plain.folders[b"Old"]
    plain.folders[b"Never open"] = FakeFolder()
    plain.closed |= {b"Locked", b"Never open"}
    # What was read from a folder that doesn't open now stays.
    assert run(store, plain) == SyncResult(folders=1, closed_folders=2, removed=1)
    assert subjects(store) == ["Number 1"]
    assert len(store.sources()) == 2


def test_the_owner_is_known_without_a_sent_folder(store: InboxStore, plain: FakeImap) -> None:
    plain.folders[b"Verschickt"] = FakeFolder()
    sent = (
        b"From: me@home.example\nTo: Ann <ann@work.example>\nSubject: Hi\nMessage-ID: <a@b>\n\nHi\n"
    )
    plain.folders[b"Verschickt"].add(Mail(sent))
    plain.folders[b"INBOX"].add(Mail(email(1)))
    run(store, plain)
    refresh_signals(store)
    senders = {row["id"]: row["from_addr"] for row in store.iter_messages(("from_addr",))}
    found = {senders[s["message_id"]]: s["sender"] for s in store.iter_signals()}
    assert found == {NAME: "owner", "ann@work.example": "person"}


def test_a_stranger_who_writes_the_owners_address_isnt_the_owner(
    store: InboxStore, plain: FakeImap
) -> None:
    """This server adds no Authentication-Results header, which would tell."""
    forged = f"From: {NAME}\nTo: Eve <eve@evil.example>\nSubject: x\nMessage-ID: <f@x>\n\nHi\n"
    plain.folders[b"INBOX"].add(Mail(forged.encode()))
    plain.folders[b"INBOX"].add(Mail(email(1, sender="Eve <eve@evil.example>")))
    run(store, plain)
    refresh_signals(store)
    assert {s["sender"] for s in store.iter_signals()} == {"unknown"}


# --- Large emails ------------------------------------------------------------------------------


def _with_photo(text_after: str = "Can you confirm by Friday?") -> bytes:
    photo = base64.encodebytes(b"\xff\xd8" + b"p" * 300_000).decode()
    return (
        "From: ann@work.example\nTo: me@home.example\nSubject: Photo\nMessage-ID: <p@work.example>\n"
        'MIME-Version: 1.0\nContent-Type: multipart/mixed; boundary="one two"\n\nnot shown\n--one two\n'
        "Content-Type: multipart/alternative; boundary=inner\n\n--inner\nContent-Type: text/plain\n\n"
        "Here is the photo.\n--inner\nContent-Type: text/html\n\n<p>Here is the photo.</p>\n--inner--\n"
        '--one two\nContent-Type: image/jpeg; name="caf=C3=A9.jpg"\n'
        "Content-Disposition: attachment; filename*=UTF-8''caf%C3%A9.jpg\n"
        f"Content-Transfer-Encoding: base64\n\n{photo}--one two\nContent-Type: text/plain\n\n{text_after}\n"
        "--one two\nContent-Type: message/rfc822\n\nSubject: Fwd\nContent-Type: text/plain\n\n"
        f"{'inside ' * 4_000}\n--one two\nContent-Type: text/x-log\nContent-Disposition: attachment; "
        f"filename=run.log\n\n{'line of a log' * 3_000}\n--one two--\n"
    ).encode()


def test_attachments_stay_on_the_server(store: InboxStore, gmail: FakeImap) -> None:
    raw = _with_photo()
    gmail.all_mail.add(Mail(raw, thread=3, labels=[b"\\Inbox"]))
    account = Account(NAME, "localhost", gmail.port, tls=False)
    with MailServer.sign_in(account, PASSWORD) as server:
        assert sync_mailbox(store, server, account).added == 1
        assert len(raw) > 400_000
        assert server.received < 8_000
    ((found),) = [store.get_message(row["id"]) for row in store.iter_messages(("id",))]
    assert found is not None
    whole = parse_message(gmail.all_mail.mail[101].raw)
    assert found["text"] == whole.text
    assert "Can you confirm by Friday?" in found["text"]
    assert (found["gm_labels"], found["gm_thread_id"]) == (["Inbox", "Unread"], "3")
    assert found["size"] == whole.size
    names = ["café.jpg", "message.eml", "run.log"]
    assert [name for name, _ in found["attachments"]] == names == [n for n, _ in whole.attachments]
    for (_, about), (_, exactly) in zip(found["attachments"], whole.attachments, strict=True):
        assert abs(about - exactly) <= max(80, exactly // 1_000)


def _ask(raw: bytes) -> Callable[[Any], dict[str, Any]]:
    return lambda items: {item: _fake_imap.part_of(raw, item[5:-1]) for item in items}


def _described(raw: bytes) -> Any:
    from quietpost.inbox import imap

    return imap._values([_fake_imap.structure(raw)])[0]


@pytest.mark.parametrize(
    "change",
    [
        "single part",
        "refused",
        "missing item",
        "no boundary",
        "text called an image",
        "too deep",
        "too many",
        "nonsense",
        "nothing to gain",
        "a delivery report",
    ],
)
def test_when_the_description_doesnt_fit_the_whole_email_is_read(change: str) -> None:
    raw = re.sub(rb"\r?\n", b"\r\n", _with_photo())
    limits, ask, structure = Limits(), _ask(raw), _described(raw)
    assert read_large(ask, structure, len(raw), limits) is not None
    if change == "single part":
        structure = [b"TEXT", b"PLAIN", None, None, None, b"7BIT", b"500000", b"10"]
    elif change == "refused":
        ask = lambda items: {}  # noqa: E731
    elif change == "missing item":
        usual = ask
        ask = lambda items: {k: v for k, v in usual(items).items() if k != "BODY[3]"}  # noqa: E731
    elif change == "no boundary":
        usual = ask
        ask = lambda items: {**usual(items), "BODY[HEADER]": b"Subject: x\r\n\r\n"}  # noqa: E731
    elif change == "text called an image":
        # The parser would show this part, so its text mustn't be left out in silence.
        structure[2] = [b"IMAGE", b"PNG", None, None, None, b"7BIT", b"500000"]
    elif change == "too deep":
        limits = Limits(max_depth=1)
    elif change == "too many":
        limits = Limits(max_parts=4)
    elif change == "nonsense":
        structure = [[b"IMAGE"], [None, b"x"], b"MIXED"]
    elif change == "nothing to gain":
        raw = re.sub(rb"\r?\n", b"\r\n", email(1))
        structure = [[b"TEXT", b"PLAIN", None, None, None, b"7BIT", b"900000", b"10"], b"MIXED"]
    else:
        structure[1] = [b"MESSAGE", b"DELIVERY-STATUS", None, None, None, b"7BIT", b"500000"]
    assert read_large(ask, structure, len(raw), limits) is None


@pytest.mark.parametrize(
    "header",
    [
        "Content-Type: multipart/mixed; boundary*=utf-8''%C3%A9",
        "Content-Type: multipart/mixed; boundary*=bogus''%ff",
        'Content-Type: multipart/mixed; boundary=""',
    ],
)
def test_an_odd_header_means_reading_it_whole(header: str) -> None:
    """The server may still find parts where Python's library raises or finds none. An email
    that raised would stop every sync at the same place."""
    raw = re.sub(rb"\r?\n", b"\r\n", _with_photo())
    usual = _ask(raw)
    odd = f"Subject: x\r\n{header}\r\n\r\n".encode()
    ask = lambda items: {**usual(items), "BODY[HEADER]": odd}  # noqa: E731
    assert read_large(ask, _described(raw), len(raw)) is None


_line = st.text(st.sampled_from("ab \u00e9-=<>&"), max_size=30)
_text = st.lists(_line, max_size=4).map("\r\n".join)
_leaf_headers = st.sampled_from(
    [
        "Content-Type: text/plain; charset=utf-8",
        "Content-Type: text/html; charset=utf-8",
        "Content-Type: text/csv\r\nContent-Disposition: attachment; filename=a.csv",
        "Content-Type: text/plain; name=b.txt",
        "Content-Type: application/pdf; name=c.pdf",
        "Content-Type: image/png\r\nContent-Disposition: inline",
        "Content-Type: application/octet-stream\r\nContent-Transfer-Encoding: 8bit",
        "",
    ]
)
_leaf = st.tuples(_leaf_headers, _text)
_tree = st.recursive(
    _leaf,
    lambda inner: st.tuples(
        st.sampled_from(["mixed", "alternative", "related"]),
        st.lists(inner, min_size=1, max_size=4),
    ),
    max_leaves=10,
)


def _written(tree: Any, name: str = "b") -> str:
    head, contents = tree
    if isinstance(contents, str):
        return f"{head}\r\n\r\n{contents}" if head else f"\r\n{contents}"
    parts = "".join(
        f"--{name}\r\n{_written(part, f'{name}{i}')}\r\n" for i, part in enumerate(contents)
    )
    return (
        f"Content-Type: multipart/{head}; boundary={name}\r\n\r\nto no one\r\n{parts}--{name}--\r\n"
    )


@settings(deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(st.lists(_tree, min_size=1, max_size=4), st.integers(1, 40))
def test_an_email_in_pieces_reads_like_the_whole(trees: list[Any], worth_leaving: int) -> None:
    raw = f"Subject: x\r\n{_written(('mixed', trees))}".encode()
    whole = parse_message(raw)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(large, "_WORTH_LEAVING", worth_leaving)
        patch.setattr(large, "_WORTH_THE_WORK", 0)
        patch.setattr(large, "_ITEMS_AT_ONCE", 3)
        found = read_large(_ask(raw), _described(raw), len(raw))
    assert found is not None
    assert (found.text, found.marks, found.text_source) == (
        whole.text,
        whole.marks,
        whole.text_source,
    )
    # Nothing here is in base64, so the server's sizes are exact.
    assert found.attachments == whole.attachments
    assert (found.size, found.problems) == (whole.size, whole.problems)


# --- The store -------------------------------------------------------------------------------------


def test_a_store_from_before_keeps_its_mail_and_takes_folders(
    tmp_path: Path, gmail: FakeImap
) -> None:
    export, _ = generate(size=250).write(tmp_path / "takeout")
    path = tmp_path / "old.db"
    with InboxStore(path) as store:
        import_mbox(store, export)
        refresh_signals(store)
        before = (store.sources(), store.message_count(), list(store.iter_signals()))
    # Back to the sources table of schema 5.
    with sqlite3.connect(path) as db:
        columns = (
            "id, kind, path, size, head_sha256, head_bytes, offset, finished, updated_at, demo"
        )
        db.executescript(
            "PRAGMA foreign_keys=OFF; BEGIN;"
            "CREATE TABLE s5 (id INTEGER PRIMARY KEY, kind TEXT NOT NULL CHECK (kind IN ('mbox')), "
            "path TEXT NOT NULL UNIQUE, size INTEGER NOT NULL, head_sha256 TEXT NOT NULL, "
            "head_bytes INTEGER NOT NULL, offset INTEGER NOT NULL DEFAULT 0, "
            "finished INTEGER NOT NULL DEFAULT 0, updated_at TEXT NOT NULL, demo INTEGER NOT NULL DEFAULT 0);"
            f"INSERT INTO s5 SELECT {columns} FROM sources; DROP TABLE sources;"
            "ALTER TABLE s5 RENAME TO sources; PRAGMA user_version=5; COMMIT;"
        )
    db.close()
    with InboxStore(path) as store:
        assert (store.sources(), store.message_count(), list(store.iter_signals())) == before
        assert store.db.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
        assert store.db.execute("PRAGMA foreign_key_check").fetchall() == []
        assert store.db.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        gmail.all_mail.add(Mail(email(1)))
        assert run(store, gmail).added == 1
        with pytest.raises(sqlite3.IntegrityError), store.db:
            store.add_skipped(999, 1, 1, "size")
