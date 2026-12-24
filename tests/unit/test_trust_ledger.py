"""The record of outbound connections (trust/ledger.py)."""

import sqlite3
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from quietpost.config import get_settings
from quietpost.trust import ledger
from quietpost.trust.ledger import Connection, Ledger

PAGE = Connection("example.com", 443, "93.184.215.14", "internet", "web-page")
REFUSED = Connection("router.lan", 80, "192.168.1.1", "local-network", "web-page", allowed=False)


def _with(folder: Path, count: int) -> Ledger:
    record = Ledger(folder / "connections.db")
    for port in range(1, count + 1):
        record.record(Connection("example.com", port, "93.184.215.14", "internet", "web-page"))
    return record


def _by_hand(record: Ledger, *statements: str) -> None:
    """Change the file the way someone with a database editor would."""
    with sqlite3.connect(record.path) as db:
        for name in ("connections_never_change", "connections_never_go"):
            db.execute(f"DROP TRIGGER IF EXISTS {name}")
        for statement in statements:
            db.execute(statement)
    db.close()


def test_an_entry_comes_back_as_it_was_recorded(tmp_path: Path) -> None:
    record = Ledger(tmp_path / "new folder" / "connections.db")
    before = datetime.now(UTC)
    record.record(PAGE)
    record.record(REFUSED)

    newest, oldest = record.entries(10)
    assert (newest.id, newest.connection) == (2, REFUSED)
    assert (oldest.id, oldest.connection) == (1, PAGE)
    assert before - timedelta(seconds=1) <= datetime.fromisoformat(oldest.at) <= datetime.now(UTC)
    assert record.first_broken() is None


def test_reading_an_empty_record_makes_no_file(tmp_path: Path) -> None:
    record = Ledger(tmp_path / "connections.db")

    assert record.entries(10) == []
    assert record.totals(datetime.now(UTC)) == ledger.Totals(0, 0, 0, None, None)
    assert record.first_broken() is None
    assert not record.path.exists()


def test_entries_come_in_parts_newest_first(tmp_path: Path) -> None:
    record = _with(tmp_path, 7)

    assert [entry.id for entry in record.entries(3)] == [7, 6, 5]
    assert [entry.id for entry in record.entries(3, before=5)] == [4, 3, 2]
    assert [entry.id for entry in record.entries(3, before=1)] == []


def test_totals_count_refusals_apart(tmp_path: Path) -> None:
    record = Ledger(tmp_path / "connections.db")
    record.record(REFUSED)
    record.record(PAGE)
    record.record(PAGE)
    record.record(REFUSED)
    now = datetime.now(UTC)

    today = record.totals(now - timedelta(hours=1))
    assert (today.made, today.refused, today.made_since) == (2, 2, 2)
    # First and last are of the connections made, not of the refusals around them.
    assert [today.first, today.last] == [record.entries(9)[2].at, record.entries(9)[1].at]
    assert record.totals(now + timedelta(hours=1)).made_since == 0


def test_totals_since_a_time_in_another_time_zone(tmp_path: Path) -> None:
    record = _with(tmp_path, 1)
    india = datetime.now(UTC).astimezone(datetime.strptime("+0530", "%z").tzinfo)

    assert record.totals(india - timedelta(minutes=5)).made_since == 1
    assert record.totals(india + timedelta(minutes=5)).made_since == 0


@pytest.mark.parametrize(
    ("change", "broken_at"),
    [
        ("UPDATE connections SET host = 'other.example' WHERE id = 3", 3),
        ("UPDATE connections SET allowed = 0 WHERE id = 1", 1),
        ("UPDATE connections SET at = '2020-01-01T00:00:00.000+00:00' WHERE id = 5", 5),
        ("DELETE FROM connections WHERE id = 1", 1),
        ("DELETE FROM connections WHERE id = 3", 3),
        # From the end: the last entries still follow each other, but the numbers used don't fit.
        ("DELETE FROM connections WHERE id >= 4", 4),
        ("DELETE FROM connections", 1),
    ],
)
def test_a_changed_or_removed_entry_shows(tmp_path: Path, change: str, broken_at: int) -> None:
    record = _with(tmp_path, 5)
    assert record.first_broken() is None

    _by_hand(record, change)

    assert record.first_broken() == broken_at
    # What is recorded later doesn't cover it up.
    record.record(PAGE)
    assert record.first_broken() == broken_at


def test_an_entry_with_a_new_hash_breaks_the_next_one(tmp_path: Path) -> None:
    """Changing an entry and its own hash isn't enough: the next entry holds the old one."""
    record = _with(tmp_path, 3)
    first = record.entries(9)[-1]
    forged = Connection("quiet.example", 1, "93.184.215.14", "internet", "web-page")
    digest = ledger._hash("0" * 64, 1, first.at, forged)

    _by_hand(
        record, f"UPDATE connections SET host = 'quiet.example', hash = '{digest}' WHERE id = 1"
    )

    assert record.first_broken() == 2


def test_quietpost_itself_cannot_change_an_entry(tmp_path: Path) -> None:
    record = _with(tmp_path, 2)
    db = sqlite3.connect(record.path)
    try:
        with pytest.raises(sqlite3.IntegrityError, match="never changed"):
            db.execute("UPDATE connections SET host = 'x' WHERE id = 1")
        with pytest.raises(sqlite3.IntegrityError, match="never removed"):
            db.execute("DELETE FROM connections WHERE id = 2")
    finally:
        db.close()


def test_two_writers_keep_one_chain(tmp_path: Path) -> None:
    """`serve` and `doctor` can both be recording: entries must not follow the same one."""
    path = tmp_path / "connections.db"

    def write() -> None:
        for _ in range(15):
            Ledger(path).record(PAGE)

    writers = [threading.Thread(target=write) for _ in range(4)]
    for writer in writers:
        writer.start()
    for writer in writers:
        writer.join()

    assert [entry.id for entry in Ledger(path).entries(100)] == list(range(60, 0, -1))
    assert Ledger(path).first_broken() is None


def test_a_record_from_a_newer_version_is_left_alone(tmp_path: Path) -> None:
    record = _with(tmp_path, 1)
    _by_hand(record, "PRAGMA user_version = 99")
    before = record.path.read_bytes()

    with pytest.raises(sqlite3.DatabaseError, match="newer Quietpost"):
        record.record(PAGE)
    assert record.path.read_bytes() == before


def test_the_record_is_next_to_the_memory(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("QUIETPOST_DB_PATH", str(tmp_path / "data" / "quietpost.db"))
    get_settings.cache_clear()

    assert ledger.current().path == tmp_path / "data" / "connections.db"


def test_without_a_setup_the_record_is_in_the_users_data_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`quietpost doctor --online` in some folder must not start a record there."""
    monkeypatch.delenv("QUIETPOST_DB_PATH")
    get_settings.cache_clear()

    assert ledger.current().path == tmp_path / "user-data" / "connections.db"


def test_init_keeps_the_record_in_the_folder_it_is_setting_up(tmp_path: Path) -> None:
    usual = ledger.current().path
    with pytest.raises(RuntimeError), ledger.kept_in(tmp_path / "chosen"):
        assert ledger.current().path == tmp_path / "chosen" / "connections.db"
        raise RuntimeError("stopped half-way")
    assert ledger.current().path == usual
