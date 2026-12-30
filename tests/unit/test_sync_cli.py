"""`quietpost sync`, and what the other commands do with a synced mailbox."""

from __future__ import annotations

import sys
from collections.abc import Iterator
from datetime import date
from pathlib import Path
from typing import Any

import pytest

from quietpost import cli, sync_cli
from quietpost.config import get_settings
from quietpost.demo import generate
from quietpost.inbox import password
from quietpost.inbox.imap import Account, MailServer, SignInRefusedError
from quietpost.inbox.password import _vault as real_vault
from quietpost.inbox.store import InboxStore, StoredReply
from quietpost.trust.disk import Encryption

from ._fake_imap import NAME, PASSWORD, READ_ONLY, FakeFolder, FakeImap, Mail, fake_imap
from .test_sync import email


class Vault:
    """The system's vault, for a test."""

    def __init__(self) -> None:
        self.kept: dict[tuple[str, str], str] = {}

    def get_password(self, service: str, name: str) -> str | None:
        return self.kept.get((service, name))

    def set_password(self, service: str, name: str, secret: str) -> None:
        self.kept[(service, name)] = secret

    def delete_password(self, service: str, name: str) -> None:
        del self.kept[(service, name)]


KEY = ("Quietpost mail on localhost", NAME)


@pytest.fixture
def vault(monkeypatch: pytest.MonkeyPatch) -> Vault:
    made = Vault()
    monkeypatch.setattr(password, "_vault", lambda: (made, "the test vault"))
    return made


@pytest.fixture
def typed(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """What the user types when asked for a password, in order. Empty: asking fails."""
    answers: list[str] = []
    monkeypatch.setattr(sync_cli, "has_keyboard", lambda: True)
    monkeypatch.setattr(sync_cli, "getpass", lambda prompt: (print(prompt), answers.pop(0))[1])
    monkeypatch.setattr("quietpost.mail_cli.encryption", lambda folder: Encryption("on", ""))
    return answers


@pytest.fixture
def server(vault: Vault, typed: list[str]) -> Iterator[FakeImap]:
    with fake_imap() as fake:
        fake.folders[b"INBOX"] = FakeFolder()
        for number in range(3):
            fake.folders[b"INBOX"].add(Mail(email(number)))
        yield fake


def sync(fake: FakeImap, *options: str) -> int:
    return cli.main(["sync", NAME, "--server", f"localhost:{fake.port}", "--no-tls", *options])


def stored() -> tuple[int, list[str]]:
    with InboxStore(get_settings().inbox_file) as store:
        assert store.signals_state()[0] == store.message_count()
        return store.message_count(), [source.kind for source in store.sources()]


def test_the_first_sync_asks_for_the_password_and_the_next_doesnt(
    server: FakeImap, vault: Vault, typed: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    typed.append(PASSWORD)
    assert sync(server) == 0
    out = capsys.readouterr().out
    assert "Quietpost keeps the password in the test vault and nowhere else." in out
    assert "Read 3 emails" in out
    assert "3 in the store" in out
    assert "emails wait for your answer" in out
    assert "LOGIN 1, CAPABILITY 1, LIST 1, EXAMINE 2, UID SEARCH 1, UID FETCH 2, LOGOUT 1." in out
    assert vault.kept == {KEY: PASSWORD}
    assert stored() == (3, ["imap"])

    server.folders[b"INBOX"].add(Mail(email(3)))
    # Which mailbox is known from the store by now.
    assert cli.main(["sync"]) == 0
    assert "Read 1 email in" in capsys.readouterr().out
    assert stored() == (4, ["imap"])
    assert set(server.names()) == READ_ONLY


def test_a_reply_goes_with_the_email_that_it_answers(server: FakeImap, typed: list[str]) -> None:
    typed.append(PASSWORD)
    assert sync(server) == 0
    path = get_settings().inbox_file
    with InboxStore(path) as store:
        answered = [store.get_message(number) for number in (1, 2)]
        for number, message in enumerate(answered):
            assert message is not None
            text = f"zebra{number}"
            store.save_reply(message, StoredReply("yes", text, text, "", "", "", ""))
    folder = server.folders[b"INBOX"]
    del folder.mail[min(folder.mail)]
    assert cli.main(["sync"]) == 0
    with InboxStore(path) as store:
        kept = [store.get_reply(message) for message in answered if message]
        assert [reply and reply.text for reply in kept] == [None, "zebra1"]
    assert b"zebra0" not in path.read_bytes()


def test_nothing_private_is_printed(
    server: FakeImap, typed: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    server.folders[b"Divorce lawyer"] = FakeFolder()
    server.folders[b"Divorce lawyer"].add(Mail(email(7, sender="Lena Hart <lena@hart.example>")))
    server.closed.add(b"Old secrets")
    server.folders[b"Old secrets"] = FakeFolder()
    typed.append(PASSWORD)
    assert sync(server) == 0
    captured = capsys.readouterr()
    assert "Folders that the server didn't open: 1" in captured.out
    for text in (PASSWORD, "Divorce", "secrets", "Lena", "hart.example", "Number 7"):
        assert text not in captured.out + captured.err


def test_the_password_isnt_kept_when_asked_not_to(
    server: FakeImap, vault: Vault, typed: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    typed += [PASSWORD, PASSWORD]
    assert sync(server, "--no-save") == 0
    out = capsys.readouterr().out
    assert "The password isn't saved" in out
    assert "test vault" not in out
    assert vault.kept == {}
    assert sync(server, "--no-save") == 0
    assert typed == []


def test_a_system_without_a_vault(
    server: FakeImap,
    typed: list[str],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(password, "_vault", lambda: None)
    typed.append(PASSWORD)
    assert sync(server) == 0
    out = capsys.readouterr().out
    assert "nowhere else" not in out
    assert "The password isn't saved" in out


def test_a_wrong_password_is_not_kept_and_costs_nothing(
    server: FakeImap,
    vault: Vault,
    typed: list[str],
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    export, _ = generate(size=250).write(tmp_path / "takeout")
    assert cli.main(["import", str(export)]) == 0
    typed.append("wrong")
    assert sync(server, "--replace") == 1
    assert "Invalid credentials" in capsys.readouterr().out
    assert vault.kept == {}
    # The mail that was to be replaced is still there.
    assert stored() == (250, ["mbox"])


def test_a_saved_password_that_doesnt_work_any_more_is_asked_for_again(
    server: FakeImap, vault: Vault, typed: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    vault.kept[KEY] = "old"
    typed.append(PASSWORD)
    assert sync(server) == 0
    assert "That was the saved password." in capsys.readouterr().out
    assert vault.kept == {KEY: PASSWORD}


def test_without_a_terminal_no_password_is_read(
    server: FakeImap,
    typed: list[str],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """So a program that runs this command can't be the one that types it."""
    monkeypatch.setattr(sync_cli, "has_keyboard", lambda: False)
    typed.append(PASSWORD)
    assert sync(server) == 1
    assert "terminal window" in capsys.readouterr().out
    assert typed == [PASSWORD]
    assert server.connections == 0


def test_gmail_is_told_that_it_takes_an_app_password(
    vault: Vault,
    typed: list[str],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    asked: list[tuple[Account, str]] = []

    def refuse(account: Account, secret: str) -> Any:
        asked.append((account, secret))
        raise SignInRefusedError("The server refused LOGIN: no")

    monkeypatch.setattr(MailServer, "sign_in", refuse)
    # As Google shows it, with the spaces that a browser copies.
    typed.append("abcd efgh\N{NO-BREAK SPACE}ijkl mnop ")
    assert cli.main(["sync", "me@gmail.com"]) == 1
    out = capsys.readouterr().out
    assert asked == [(Account("me@gmail.com", "imap.gmail.com"), "abcdefghijklmnop")]
    assert out.count("https://myaccount.google.com/apppasswords") == 1
    assert "Gmail takes an app password here" in out


@pytest.mark.parametrize(
    ("arguments", "says"),
    [
        ([], "Say which mailbox to read"),
        (["me@work.example"], "doesn't know the mail server of me@work.example"),
        (["me@outlook.com"], "OAuth"),
        (["me@hotmail.co.uk"], "OAuth"),
        (["me@work.example", "--server", "https://mail.work.example/"], "isn't a server"),
        (["me@work.example", "--server", "mail.work.example:many"], "isn't a server"),
        (["me@work.example", "--server", ""], "doesn't know the mail server"),
    ],
)
def test_what_is_missing_is_explained_before_anything_is_asked(
    arguments: list[str],
    says: str,
    vault: Vault,
    typed: list[str],
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert cli.main(["sync", *arguments]) == 1
    assert says in capsys.readouterr().out


@pytest.mark.parametrize("months", ["0", "-3", "1201", "many"])
def test_a_senseless_number_of_months(months: str) -> None:
    with pytest.raises(SystemExit) as stopped:
        cli.main(["sync", "me@gmail.com", "--months", months])
    assert stopped.value.code == 2


@pytest.mark.parametrize(
    ("today", "months", "first"),
    [
        (date(2026, 12, 24), 12, date(2025, 12, 24)),
        (date(2026, 1, 31), 11, date(2025, 2, 28)),
        (date(2026, 3, 30), 1, date(2026, 2, 28)),
        (date(2026, 1, 5), 1, date(2025, 12, 5)),
        (date(2026, 1, 5), 1_200, date(1926, 1, 5)),
    ],
)
def test_the_first_day(
    today: date, months: int, first: date, monkeypatch: pytest.MonkeyPatch
) -> None:
    class Today(date):
        @classmethod
        def today(cls) -> date:  # type: ignore[override]
            return today

    monkeypatch.setattr(sync_cli, "date", Today)
    assert sync_cli._first_day(months) == first
    assert sync_cli._first_day(None) is None


def test_how_far_back_it_reads(server: FakeImap, typed: list[str]) -> None:
    server.folders[b"INBOX"].add(Mail(email(8), received=date(2001, 1, 1)))
    typed.append(PASSWORD)
    assert sync(server) == 0
    assert stored()[0] == 3
    assert sync(server, "--all") == 0
    assert stored()[0] == 4


def test_a_connection_that_ends_is_made_again(
    server: FakeImap,
    typed: list[str],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr("quietpost.inbox.sync._BATCH", 1)
    bodies = [0]

    def every_other(command: bytes) -> bool:
        bodies[0] += b"BODY" in command
        return b"BODY" in command and bodies[0] % 2 == 0

    server.hang_up = every_other
    typed.append(PASSWORD)
    assert sync(server) == 0
    out = capsys.readouterr().out
    assert "Connecting again" in out
    assert "Read 3 emails" in out
    assert f"LOGIN {server.connections}," in out
    assert stored() == (3, ["imap"])


def test_the_report_counts_what_every_connection_did(
    server: FakeImap,
    typed: list[str],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr("quietpost.inbox.sync._BATCH", 1)
    typed.append(PASSWORD)
    assert sync(server) == 0
    inbox = server.folders[b"INBOX"]
    del inbox.mail[min(inbox.mail)]
    inbox.add(Mail(email(8)))
    inbox.add(Mail(email(9)))
    server.folders[b"Locked"] = FakeFolder()
    server.closed.add(b"Locked")
    bodies = [0]

    def the_second(command: bytes) -> bool:
        bodies[0] += b"BODY" in command
        return b"BODY" in command and bodies[0] == 2

    server.hang_up = the_second
    capsys.readouterr()
    assert sync(server) == 0
    out = capsys.readouterr().out
    assert "Connecting again" in out
    assert "Read 2 emails" in out
    assert "gone from the server or moved: 1\n" in out
    assert "Folders that the server didn't open: 1\n" in out


def test_a_connection_that_brings_nothing_isnt_tried_for_ever(
    server: FakeImap, typed: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    server.hang_up = lambda command: b"BODY" in command
    typed.append(PASSWORD)
    assert sync(server) == 1
    out = capsys.readouterr().out
    assert "The connection to the mail server broke" in out
    assert "What was read is kept." in out
    assert server.connections == 1


def test_stopping_keeps_what_was_read(
    server: FakeImap,
    typed: list[str],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr("quietpost.inbox.sync._BATCH", 1)

    def stop(done: int, total: int) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr(sys.stdout, "isatty", lambda: True, raising=False)
    monkeypatch.setattr(sync_cli, "_show_progress", stop)
    typed.append(PASSWORD)
    assert sync(server) == 130
    assert "run the same command again" in capsys.readouterr().out
    with InboxStore(get_settings().inbox_file) as store:
        assert store.message_count() == 1


# --- One mailbox at a time ----------------------------------------------------------


def test_a_file_and_an_account_replace_each_other_only_when_asked(
    server: FakeImap,
    vault: Vault,
    typed: list[str],
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    export, _ = generate(size=250).write(tmp_path / "takeout")
    assert cli.main(["import", str(export)]) == 0
    typed.append(PASSWORD)
    assert sync(server) == 1
    assert "mailbox.mbox" in (out := capsys.readouterr().out)
    assert "--replace" in out
    assert server.connections == 0
    assert sync(server, "--replace") == 0
    assert stored() == (3, ["imap"])

    assert cli.main(["import", str(export)]) == 1
    assert f"{NAME} on localhost" in capsys.readouterr().out
    assert cli.main(["import", str(export), "--replace"]) == 0
    assert f"The saved password for {NAME} is deleted." in capsys.readouterr().out
    assert vault.kept == {}
    assert stored() == (250, ["mbox"])


def test_delete_mail_deletes_the_password_too(
    server: FakeImap, vault: Vault, typed: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    typed.append(PASSWORD)
    assert sync(server) == 0
    vault.kept[("something else", "x")] = "y"
    capsys.readouterr()
    assert cli.main(["delete-mail", "--yes"]) == 0
    out = capsys.readouterr().out
    assert f"The password for {NAME}, in the test vault, goes with it." in out
    assert f"The saved password for {NAME} is deleted." in out
    assert "still there" not in out
    assert vault.kept == {("something else", "x"): "y"}
    assert not get_settings().inbox_file.exists()


def test_sync_without_a_config_says_to_run_init(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    start = tmp_path / "start"
    start.mkdir()
    monkeypatch.chdir(start)
    for name in ("QUIETPOST_DB_PATH", "QUIETPOST_CHROMA_PATH"):
        monkeypatch.delenv(name)
    get_settings.cache_clear()
    assert cli.main(["sync", "me@gmail.com"]) == 1
    assert "quietpost init" in capsys.readouterr().out
    assert list(start.iterdir()) == []


# --- The system's vault --------------------------------------------------------------


class Broken(Vault):
    def get_password(self, service: str, name: str) -> str | None:
        raise OSError("locked: hunter2")

    def set_password(self, service: str, name: str, secret: str) -> None:
        raise OSError(f"can't write {secret}")


def test_a_vault_that_fails_never_shows_the_password(
    server: FakeImap,
    typed: list[str],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(password, "_vault", lambda: (Broken(), "the broken vault"))
    typed.append(PASSWORD)
    assert sync(server) == 0
    captured = capsys.readouterr()
    assert "The password isn't saved" in captured.out
    assert PASSWORD not in captured.out + captured.err
    assert "hunter2" not in captured.out + captured.err


def test_a_password_belongs_to_one_server(vault: Vault) -> None:
    here, there = Account("me", "a.example"), Account("me", "b.example")
    assert password.save(here, "secret")
    assert password.saved(here) == "secret"
    assert password.saved(there) is None
    assert not password.forget(there)
    assert password.forget(here)
    assert password.saved(here) is None


def test_only_the_systems_own_vault_is_used(monkeypatch: pytest.MonkeyPatch) -> None:
    """Whatever keyring is told to use, such as a backend that writes a plain file."""
    monkeypatch.setenv("PYTHON_KEYRING_BACKEND", "keyring.backends.null.Keyring")
    found = real_vault()
    if sys.platform == "win32":
        assert found is not None
        assert found[1] == "Windows Credential Manager"
        # CRED_PERSIST_LOCAL_MACHINE: it doesn't follow the user to other computers.
        assert found[0].persist == 2  # type: ignore[attr-defined]
    if found is not None:
        kind = type(found[0]).__module__
        assert kind in {f"keyring.backends.{n}" for n in ("Windows", "macOS", "SecretService")}
