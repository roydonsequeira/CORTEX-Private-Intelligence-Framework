"""`quietpost import` and `quietpost demo` (mail_cli.py)."""

from __future__ import annotations

import os
import signal
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from quietpost import cli, mail_cli
from quietpost.config import get_settings
from quietpost.demo import generate
from quietpost.inbox.mbox import import_mbox
from quietpost.inbox.store import InboxStore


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
