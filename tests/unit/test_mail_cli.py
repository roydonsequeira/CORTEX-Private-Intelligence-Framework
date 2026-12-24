"""`quietpost import` and `quietpost demo` (mail_cli.py)."""

from __future__ import annotations

import os
import signal
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from quietpost import cli, mail_cli
from quietpost.config import get_settings
from quietpost.demo import generate
from quietpost.inbox.mbox import import_mbox
from quietpost.inbox.store import InboxStore
from quietpost.trust.disk import Encryption


@pytest.fixture
def export(tmp_path: Path) -> Path:
    mbox, _ = generate(size=250).write(tmp_path / "takeout")
    return mbox


def stored() -> tuple[int, list[str]]:
    with InboxStore(get_settings().inbox_file) as store:
        assert store.signals_state()[0] == store.message_count()
        return store.message_count(), [Path(s.path).name for s in store.sources()]


# --- quietpost import -------------------------------------------------------------


def test_import_reads_a_file_and_prints_counts_only(
    export: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    before = export.read_bytes()
    assert cli.main(["import", str(export)]) == 0
    out = capsys.readouterr().out
    assert "Read 250 emails" in out
    assert "emails wait for your answer" in out
    assert stored() == (250, ["mailbox.mbox"])
    assert export.read_bytes() == before
    # Whoever sends an email chooses its words, so none of them reach the terminal.
    with InboxStore(get_settings().inbox_file) as store:
        for row in store.iter_messages(("from_name", "from_addr", "subject")):
            assert row["from_addr"] not in out
            assert not row["subject"] or row["subject"] not in out
    # No breach list has been downloaded, so nothing is said about breaches.
    assert "breach" not in out


@pytest.mark.parametrize(
    ("count", "lines"),
    [
        (1, ["1  email waits for", "1  organisation has your", "1  sender looks risky"]),
        (2, ["2  emails wait for", "2  organisations have your", "2  senders look risky"]),
    ],
)
def test_the_counts_agree_with_their_words(
    count: int,
    lines: list[str],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    found = {
        "people_waiting": SimpleNamespace(known=True),
        "organisations": SimpleNamespace(has_account=False),
        "risky_senders": SimpleNamespace(only_new_address=False),
    }
    for name, one in found.items():
        monkeypatch.setattr(mail_cli, name, lambda *_, one=one: [one] * count)
    with InboxStore(tmp_path / "inbox.db") as store:
        mail_cli.print_audit(store)
    out = capsys.readouterr().out
    for line in lines:
        assert line in out


def test_importing_the_same_file_again_adds_nothing(
    export: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["import", str(export)]) == 0
    capsys.readouterr()
    assert cli.main(["import", str(export)]) == 0
    assert "Read 0 emails" in capsys.readouterr().out
    assert stored() == (250, ["mailbox.mbox"])


def test_a_second_export_needs_replace(
    export: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    newer, _ = generate(seed=2, size=300).write(tmp_path / "newer")
    newer = newer.rename(newer.with_name("newer.mbox"))
    assert cli.main(["import", str(export)]) == 0
    assert cli.main(["import", str(newer)]) == 1
    assert "--replace" in capsys.readouterr().out
    assert stored() == (250, ["mailbox.mbox"])
    assert cli.main(["import", str(newer), "--replace"]) == 0
    assert stored() == (300, ["newer.mbox"])


@pytest.mark.parametrize(
    ("name", "contents", "says"),
    [
        ("missing.mbox", None, "There is no file"),
        ("takeout.zip", b"PK\x03\x04", "Unpack it first"),
        ("notes.mbox", b"Dear diary\n", "isn't an mbox file"),
        ("empty.mbox", b"", "isn't an mbox file"),
        ("folder", "folder", "a folder with no .mbox file"),
        ("Takeout", "mail", "Name the file in it"),
    ],
)
def test_a_wrong_file_is_explained_and_nothing_is_removed(
    export: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    name: str,
    contents: bytes | str | None,
    says: str,
) -> None:
    assert cli.main(["import", str(export)]) == 0
    path = tmp_path / name
    if isinstance(contents, bytes):
        path.write_bytes(contents)
    elif contents:
        path.mkdir(exist_ok=True)
        if contents == "mail":
            (path / "Mail").mkdir()
            (path / "Mail" / "All mail.mbox").write_bytes(b"From x\n\n")
    assert cli.main(["import", str(path), "--replace"]) == 1
    assert says in capsys.readouterr().out
    assert stored() == (250, ["mailbox.mbox"])


def test_import_without_a_config_says_to_run_init_and_creates_nothing(
    export: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    start = tmp_path / "start"
    start.mkdir()
    monkeypatch.chdir(start)
    for name in ("QUIETPOST_DB_PATH", "QUIETPOST_CHROMA_PATH"):
        monkeypatch.delenv(name)
    get_settings.cache_clear()
    assert cli.main(["import", str(export)]) == 1
    assert "quietpost init" in capsys.readouterr().out
    assert list(start.iterdir()) == []


def test_a_stopped_import_goes_on_from_where_it_was(
    export: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def interrupted(store: InboxStore, path: Path, **options: Any) -> Any:
        def stop(_done: int, _size: int) -> None:
            raise KeyboardInterrupt

        return import_mbox(store, path, batch_size=100, progress=stop)

    monkeypatch.setattr(mail_cli, "import_mbox", interrupted)
    assert cli.main(["import", str(export)]) == 130
    assert "go on from there" in capsys.readouterr().out
    monkeypatch.setattr(mail_cli, "import_mbox", import_mbox)
    assert cli.main(["import", str(export)]) == 0
    assert "Read 150 emails" in capsys.readouterr().out
    assert stored() == (250, ["mailbox.mbox"])


@pytest.mark.parametrize(
    ("megabytes", "processors", "workers"),
    [(1, 16, 1), (49, 16, 1), (50, 16, 4), (5_000, 4, 3), (5_000, 1, 1), (5_000, None, 1)],
)
def test_only_a_large_file_gets_worker_processes(
    monkeypatch: pytest.MonkeyPatch, megabytes: int, processors: int | None, workers: int
) -> None:
    monkeypatch.setattr(os, "cpu_count", lambda: processors)
    assert mail_cli.workers_for(megabytes * 2**20) == workers


@pytest.mark.parametrize("state", ["on", "off", "unknown"])
def test_import_says_when_the_drive_may_not_be_encrypted(
    export: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], state: Any
) -> None:
    asked = []

    def encryption(folder: Path) -> Encryption:
        asked.append(folder)
        return Encryption(state, "What the system says about the drive.")

    monkeypatch.setattr(mail_cli, "encryption", encryption)
    assert cli.main(["import", str(export)]) == 0
    out = capsys.readouterr().out
    assert asked == [get_settings().inbox_file.parent]
    assert ("What the system says about the drive." in out) == (state != "on")
    assert ("quietpost delete-mail" in out) == (state != "on")


# --- quietpost delete-mail --------------------------------------------------------


@pytest.fixture
def data(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A data folder with memory, tasks and the record of connections in it, and a
    temporary folder of its own, so that no check of this computer's owner is found."""
    folder = tmp_path / "data"
    folder.mkdir()
    for name in ("quietpost.db", "tasks.db", "connections.db"):
        (folder / name).write_bytes(b"not mail")
    monkeypatch.setenv("QUIETPOST_DB_PATH", str(folder / "quietpost.db"))
    monkeypatch.setenv("QUIETPOST_TASK_DB_PATH", str(folder / "tasks.db"))
    get_settings.cache_clear()
    temporary = tmp_path / "temporary"
    temporary.mkdir()
    monkeypatch.setattr("tempfile.tempdir", str(temporary))
    return folder


NOT_MAIL = ["connections.db", "quietpost.db", "tasks.db"]


def names(folder: Path) -> list[str]:
    return sorted(path.name for path in folder.iterdir())


def answer(monkeypatch: pytest.MonkeyPatch, *answers: str) -> list[str]:
    """Answer each question in turn, then have no terminal. Returns the questions."""
    asked: list[str] = []

    def ask(question: str) -> str:
        asked.append(question)
        if len(asked) > len(answers):
            raise EOFError
        return answers[len(asked) - 1]

    monkeypatch.setattr("builtins.input", ask)
    return asked


def test_delete_mail_leaves_no_file_of_it_and_nothing_else_is_touched(
    export: Path, data: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["import", str(export)]) == 0
    assert names(data) == ["connections.db", "inbox.db", "quietpost.db", "tasks.db"]
    capsys.readouterr()
    asked = answer(monkeypatch, "y")
    assert cli.main(["delete-mail"]) == 0
    out = capsys.readouterr().out
    assert len(asked) == 1
    assert "can't be undone" in asked[0]
    assert str(data / "inbox.db") in out
    assert "It holds 250 emails" in out
    assert f"still there: {export}" in out
    assert names(data) == NOT_MAIL
    assert all((data / name).read_bytes() == b"not mail" for name in NOT_MAIL)
    assert export.is_file()
    # Again: there is nothing to ask about.
    assert cli.main(["delete-mail"]) == 0
    assert "No mail is stored" in capsys.readouterr().out
    assert len(asked) == 1
    assert names(data) == NOT_MAIL


@pytest.mark.parametrize("said", ["", "n", "no", "yesterday", None])
def test_delete_mail_deletes_nothing_without_a_yes(
    export: Path,
    data: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    said: str | None,
) -> None:
    assert cli.main(["import", str(export)]) == 0
    answer(monkeypatch, *([] if said is None else [said]))
    assert cli.main(["delete-mail"]) == 1
    out = capsys.readouterr().out
    assert "Nothing was deleted." in out
    assert ("--yes" in out) == (said is None)
    assert stored() == (250, ["mailbox.mbox"])


def test_delete_mail_stopped_at_the_question_deletes_nothing(
    export: Path, data: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def stop(_question: str) -> str:
        raise KeyboardInterrupt

    assert cli.main(["import", str(export)]) == 0
    monkeypatch.setattr("builtins.input", stop)
    assert cli.main(["delete-mail"]) == 130
    assert "Nothing was deleted." in capsys.readouterr().out
    assert stored() == (250, ["mailbox.mbox"])


def test_delete_mail_with_yes_does_not_ask(
    export: Path, data: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert cli.main(["import", str(export)]) == 0
    asked = answer(monkeypatch)
    export.unlink()
    assert cli.main(["delete-mail", "--yes"]) == 0
    assert asked == []
    assert names(data) == NOT_MAIL


def test_delete_mail_waits_for_no_import(
    export: Path, data: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Deleted under a running import, the file would go on being written to on Linux."""
    assert cli.main(["import", str(export)]) == 0
    with InboxStore(data / "inbox.db") as store:
        assert cli.main(["delete-mail", "--yes"]) == 1
        assert "is open in another program. If an import is running, stop it" in capsys.readouterr().out
        assert store.message_count() == 250
    assert cli.main(["delete-mail", "--yes"]) == 0
    assert names(data) == NOT_MAIL


def test_delete_mail_also_finds_what_an_interrupted_check_left(
    export: Path, data: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    left = tmp_path / "temporary" / "quietpost-check-abc"
    left.mkdir()
    with InboxStore(left / "inbox.db") as store:
        import_mbox(store, export)
    other = tmp_path / "temporary" / "quietpost-check-mine"
    other.mkdir()
    (other / "notes.txt").write_text("not a store", encoding="utf-8")
    assert cli.main(["delete-mail", "--yes"]) == 0
    assert str(left) in capsys.readouterr().out
    assert names(tmp_path / "temporary") == ["quietpost-check-mine"]
    assert names(data) == NOT_MAIL


def test_delete_mail_never_deletes_memory_or_another_file(
    export: Path, data: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    before = export.read_bytes()
    # Memory that shares its file with mail is a store too, and holds more than mail.
    (data / "quietpost.db").unlink()
    InboxStore(data / "quietpost.db").close()
    with sqlite3.connect(data / "photos.db") as db:
        db.execute("CREATE TABLE photos (id)")
    db.close()
    for path in (data / "quietpost.db", data / "tasks.db", export, data / "photos.db"):
        monkeypatch.setenv("QUIETPOST_INBOX_PATH", str(path))
        get_settings.cache_clear()
        assert cli.main(["delete-mail", "--yes"]) == 1
        assert "[FAIL]" in capsys.readouterr().out
        assert path.is_file()
    assert export.read_bytes() == before


def test_delete_mail_deletes_a_store_that_cannot_be_read(
    export: Path, data: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["import", str(export)]) == 0
    store = data / "inbox.db"
    contents = bytearray(store.read_bytes())
    contents[100:4096] = b"\xff" * 3996
    store.write_bytes(contents)
    (data / "inbox.db-wal").write_bytes(b"mail that wasn't written back")
    assert cli.main(["delete-mail", "--yes"]) == 0
    assert "What it holds can't be read." in capsys.readouterr().out
    assert names(data) == NOT_MAIL


def test_delete_mail_reports_a_file_it_could_not_delete(
    export: Path, data: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["import", str(export)]) == 0
    monkeypatch.setattr(mail_cli, "delete_store", lambda path: None)
    assert cli.main(["delete-mail", "--yes"]) == 1
    out = capsys.readouterr().out
    assert f"Still there: {data / 'inbox.db'}" in out
    assert "Deleted." not in out


def test_delete_mail_with_a_mistyped_config_looks_nowhere(
    data: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("QUIETPOST_CONFIG", str(tmp_path / "typo.yaml"))
    assert cli.main(["delete-mail", "--yes"]) == 1
    assert "doesn't exist" in capsys.readouterr().out


# --- quietpost demo ---------------------------------------------------------------


@pytest.fixture
def served(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> dict[str, Any]:
    """Run the demo without a server, and record what the server would have used."""
    seen: dict[str, Any] = {}
    temporary = tmp_path / "temporary"
    temporary.mkdir()
    monkeypatch.setattr("tempfile.tempdir", str(temporary))
    seen["temporary"] = temporary

    def run_server(settings: Any, host: str, port: int, page: str = "") -> int:
        seen.update(settings=settings, host=host, port=port, page=page, same=get_settings() == settings)
        with InboxStore(settings.inbox_file) as store:
            seen.update(messages=store.message_count(), demo=[s.demo for s in store.sources()])
            seen["dates"] = store.date_range("1990", "2990")
        for stop in seen.get("raise", ()):
            raise stop
        for number in seen.get("signal", ()):
            signal.raise_signal(number)
        return 0

    monkeypatch.setattr(cli, "run_server", run_server)
    return seen


def test_the_demo_keeps_everything_in_a_folder_that_it_deletes(
    served: dict[str, Any], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    before = dict(os.environ)
    assert cli.main(["demo", "--port", "8123"]) == 0
    settings, temporary = served["settings"], served["temporary"]
    for name in ("db_path", "inbox_file", "chroma_path", "task_db_path", "allowed_root"):
        assert temporary in getattr(settings, name).parents, name
    assert (served["host"], served["port"], served["same"]) == ("127.0.0.1", 8123, True)
    assert (served["messages"], served["demo"]) == (mail_cli.DEMO_MESSAGES, [True])
    assert settings.warmup_on_startup is False
    # The mailbox ends now, so that nobody seems to have waited since some fixed date.
    newest = datetime.fromisoformat(served["dates"][1])
    assert timedelta(days=-1) < datetime.now(UTC) - newest < timedelta(days=4)
    # Nothing is left: not the folder, not the settings, not a store of the user's own.
    assert list(temporary.iterdir()) == []
    assert dict(os.environ) == before
    assert temporary not in get_settings().inbox_file.parents
    assert not get_settings().inbox_file.exists()
    out = capsys.readouterr().out
    assert "None of them is real" in out
    assert "of them had a known breach" in out


def test_the_demo_needs_no_config(
    served: dict[str, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    start = tmp_path / "start"
    start.mkdir()
    monkeypatch.chdir(start)
    for name in ("QUIETPOST_DB_PATH", "QUIETPOST_CHROMA_PATH"):
        monkeypatch.delenv(name)
    get_settings.cache_clear()
    assert cli.main(["demo"]) == 0
    assert served["port"] == 8000
    assert list(start.iterdir()) == []


@pytest.mark.parametrize("name", ["SIGTERM", "SIGBREAK", "SIGHUP"])
def test_the_demo_cleans_up_however_it_is_stopped(served: dict[str, Any], name: str) -> None:
    number = getattr(signal, name, None)
    if number is None:
        pytest.skip(f"no {name} on this system")
    before = signal.getsignal(number)
    served["signal"] = [number]
    with pytest.raises(SystemExit) as stopped:
        cli.main(["demo"])
    assert stopped.value.code == 128 + number
    assert list(served["temporary"].iterdir()) == []
    assert signal.getsignal(number) == before


def test_the_demo_opens_the_audit_page_when_the_ui_has_one(
    served: dict[str, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["demo"]) == 0
    assert served["page"] == ""
    assert "no Audit page" in capsys.readouterr().out
    web = tmp_path / "web"
    web.mkdir()
    (web / "audit.html").write_text("<!doctype html>", encoding="utf-8")
    monkeypatch.setattr("quietpost.api.web.WEB_DIR", web)
    assert cli.main(["demo"]) == 0
    assert served["page"] == "/audit"
    assert "no Audit page" not in capsys.readouterr().out


def test_a_closed_chroma_client_leaves_no_file_open(tmp_path: Path) -> None:
    from quietpost.memory.chroma import close_chroma_client, get_chroma_client

    path = tmp_path / "chroma-to-delete"
    get_chroma_client(path).get_or_create_collection("notes").add(ids=["1"], embeddings=[[0.1, 0.2]])
    close_chroma_client(path)
    mail_cli._delete(path)
    assert not path.exists()
    close_chroma_client(path)  # nothing to close is no error
