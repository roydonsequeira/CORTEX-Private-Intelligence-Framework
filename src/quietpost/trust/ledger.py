"""The record of the connections that leave this computer.

It is one SQLite file, `connections.db`, in the data folder. It isn't part of the mail
store, so an import never makes a connection wait and deleting the mail keeps the record.

Each entry holds a hash of itself and of the entry before it. An entry that was changed or
removed later therefore shows (`first_broken`). That catches a damaged file and an edit by
hand. It doesn't stop someone who can write the file from computing every hash again, or
from deleting the file.
"""

from __future__ import annotations

import json
import os
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from typing import Literal

from quietpost.config import get_settings
from quietpost.config import settings as config

FILE_NAME = "connections.db"
SCHEMA_VERSION = 1
# How long to wait for another process that is writing an entry, which takes milliseconds.
_BUSY_SECONDS = 5.0

# "proxy": the proxy in the system's settings made the connection. "unknown": the guard
# refused before it looked the name up.
Place = Literal["this-computer", "local-network", "internet", "proxy", "unknown"]
# "other": something in the process that isn't one of Quietpost's own clients.
Purpose = Literal["model", "mail", "web-page", "breach-list", "https-check", "traces", "other"]

# Entries are only ever added. The triggers stop a bug in Quietpost from changing one.
# AUTOINCREMENT keeps the highest number used, so entries removed from the end show too.
_SCHEMA = f"""
CREATE TABLE IF NOT EXISTS connections (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  at TEXT NOT NULL,
  host TEXT NOT NULL,
  port INTEGER NOT NULL,
  address TEXT NOT NULL,
  place TEXT NOT NULL,
  purpose TEXT NOT NULL,
  proxy TEXT NOT NULL,
  allowed INTEGER NOT NULL,
  hash TEXT NOT NULL
);
CREATE TRIGGER IF NOT EXISTS connections_never_change BEFORE UPDATE ON connections BEGIN
  SELECT RAISE(ABORT, 'entries are never changed');
END;
CREATE TRIGGER IF NOT EXISTS connections_never_go BEFORE DELETE ON connections BEGIN
  SELECT RAISE(ABORT, 'entries are never removed');
END;
PRAGMA user_version = {SCHEMA_VERSION};
"""
_COLUMNS = "id, at, host, port, address, place, purpose, proxy, allowed"
_NO_HASH = "0" * 64


@dataclass(frozen=True)
class Connection:
    host: str
    port: int
    # The IP address connected to. "" when the guard didn't get one: a proxy looks the
    # name up itself, and a host that isn't allowed is refused before it is looked up.
    address: str
    place: Place
    purpose: Purpose
    # The proxy's host and port, or "".
    proxy: str = ""
    # False for a connection that the guard refused to make.
    allowed: bool = True


@dataclass(frozen=True)
class Entry:
    id: int
    at: str  # UTC, ISO 8601
    connection: Connection


@dataclass(frozen=True)
class Totals:
    made: int
    refused: int
    made_since: int
    first: str | None
    last: str | None


def _hash(previous: str, number: int, at: str, c: Connection) -> str:
    fields = [
        previous,
        number,
        at,
        c.host,
        c.port,
        c.address,
        c.place,
        c.purpose,
        c.proxy,
        c.allowed,
    ]
    return sha256(json.dumps(fields).encode()).hexdigest()


def _entry(row: tuple[int, str, str, int, str, Place, Purpose, str, int]) -> Entry:
    number, at, host, port, address, place, purpose, proxy, allowed = row
    return Entry(number, at, Connection(host, port, address, place, purpose, proxy, bool(allowed)))


class Ledger:
    """Every method opens the file and closes it again: entries are rare, and `serve`,
    `init` and `doctor` can each be running."""

    def __init__(self, path: Path) -> None:
        self.path = path

    @contextmanager
    def _open(self) -> Iterator[sqlite3.Connection]:
        db = sqlite3.connect(self.path, timeout=_BUSY_SECONDS, isolation_level=None)
        try:
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version > SCHEMA_VERSION:
                raise sqlite3.DatabaseError(f"{self.path} was written by a newer Quietpost")
            if version < SCHEMA_VERSION:
                db.executescript(f"BEGIN IMMEDIATE;{_SCHEMA}COMMIT;")
            yield db
        finally:
            db.close()

    def record(self, connection: Connection) -> None:
        """Add an entry. Raises sqlite3.Error or OSError when it can't be kept."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._open() as db:
            # One writer at a time from here on, so two processes can't both follow the
            # same entry. Closing without COMMIT undoes everything.
            db.execute("BEGIN IMMEDIATE")
            last = db.execute("SELECT hash FROM connections ORDER BY id DESC LIMIT 1").fetchone()
            number = _highest_number(db) + 1
            at = datetime.now(UTC).isoformat(timespec="milliseconds")
            c = connection
            db.execute(
                f"INSERT INTO connections ({_COLUMNS}, hash) VALUES (?,?,?,?,?,?,?,?,?,?)",
                (
                    *(number, at, c.host, c.port, c.address, c.place, c.purpose, c.proxy),
                    *(int(c.allowed), _hash(last[0] if last else _NO_HASH, number, at, c)),
                ),
            )
            db.execute("COMMIT")

    def entries(self, limit: int, before: int | None = None) -> list[Entry]:
        """The newest entries first; with `before`, only those with a lower number."""
        if not self.path.is_file():
            return []
        with self._open() as db:
            rows = db.execute(
                f"SELECT {_COLUMNS} FROM connections WHERE ? IS NULL OR id < ? "
                "ORDER BY id DESC LIMIT ?",
                (before, before, limit),
            )
            return [_entry(row) for row in rows]

    def totals(self, since: datetime) -> Totals:
        """How many connections were made and refused, and how many made from `since` on."""
        if not self.path.is_file():
            return Totals(0, 0, 0, None, None)
        start = since.astimezone(UTC).isoformat(timespec="milliseconds")
        with self._open() as db:
            row = db.execute(
                "SELECT count(*) FILTER (WHERE allowed), count(*) FILTER (WHERE NOT allowed), "
                "count(*) FILTER (WHERE allowed AND at >= ?), min(at) FILTER (WHERE allowed), "
                "max(at) FILTER (WHERE allowed) FROM connections",
                (start,),
            ).fetchone()
        return Totals(*row)

    def first_broken(self) -> int | None:
        """The number of the first entry that is missing or doesn't match the one before
        it. None when the record is as it was written."""
        if not self.path.is_file():
            return None
        previous, expected = _NO_HASH, 1
        with self._open() as db:
            for *row, stored in db.execute(f"SELECT {_COLUMNS}, hash FROM connections ORDER BY id"):
                entry = _entry(tuple(row))
                found = _hash(previous, entry.id, entry.at, entry.connection)
                if entry.id != expected or stored != found:
                    return expected
                previous, expected = stored, expected + 1
            return expected if expected <= _highest_number(db) else None


def _highest_number(db: sqlite3.Connection) -> int:
    """The highest number an entry has had, also when that entry is gone."""
    row = db.execute("SELECT seq FROM sqlite_sequence WHERE name = 'connections'").fetchone()
    return int(row[0]) if row else 0


_folder: Path | None = None


@contextmanager
def kept_in(folder: Path) -> Iterator[None]:
    """Keep the record in this data folder meanwhile.

    For `quietpost init`, which chooses the folder before there is a config.
    """
    global _folder
    _folder = folder
    try:
        yield
    finally:
        _folder = None


def current() -> Ledger:
    """The record of the setup in use.

    It is next to the memory database. When no config file and no variable says where that
    is, it is in the user's data folder, where `quietpost init` puts one, and not in
    whatever folder the command was started in.
    """
    if _folder is not None:
        return Ledger(_folder / FILE_NAME)
    variables = {name.upper() for name in os.environ}
    chosen = config._resolve_config_path() or {"QUIETPOST_DB_PATH", "CORTEX_DB_PATH"} & variables
    folder = get_settings().db_path.parent if chosen else config.user_data_folder()
    return Ledger(folder / FILE_NAME)
