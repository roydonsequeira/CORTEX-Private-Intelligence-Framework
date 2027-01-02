"""The mail store: one SQLite database, `inbox.db`, with a full-text index.

What it keeps, and why, is in docs/design/inbox.md. Each message is keyed by
where it came from (a source and a position in it), so importing the same file
again adds nothing.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import astuple, dataclass
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from typing import Any

from quietpost.inbox.html_text import Mark
from quietpost.inbox.mime import ParsedMessage

SCHEMA_VERSION = 7
# How long to wait while another process, such as an import, is writing.
_BUSY_SECONDS = 30.0
# Windows doesn't delete a file that a program has open.
_SHARING_VIOLATION = 32

# Where mail was read from: an mbox file, or one folder on a mail server.
_SOURCES = """(
  id INTEGER PRIMARY KEY,
  kind TEXT NOT NULL CHECK (kind IN ('mbox', 'imap')),
  -- The file, or the folder as imap.Account.folder_url writes it.
  path TEXT NOT NULL UNIQUE,
  -- The file's bytes, and how many of them were read. For a folder, emails.
  size INTEGER NOT NULL,
  -- The SHA-256 of the file's first head_bytes bytes, to tell a file that grew
  -- from one that was replaced.
  head_sha256 TEXT NOT NULL,
  head_bytes INTEGER NOT NULL,
  offset INTEGER NOT NULL DEFAULT 0,
  finished INTEGER NOT NULL DEFAULT 0,
  updated_at TEXT NOT NULL,
  -- 1 for the made-up mailbox of `quietpost demo`.
  demo INTEGER NOT NULL DEFAULT 0,
  -- The folder's UIDVALIDITY: when it changes, the numbers in source_offset mean
  -- other emails.
  uidvalidity INTEGER NOT NULL DEFAULT 0
);
"""

_SCHEMA = f"""
CREATE TABLE IF NOT EXISTS sources {_SOURCES}
CREATE TABLE IF NOT EXISTS messages (
  id INTEGER PRIMARY KEY,
  source_id INTEGER NOT NULL REFERENCES sources(id),
  -- Where its "From " line starts in the file, or its UID in the folder.
  source_offset INTEGER NOT NULL,
  message_id TEXT NOT NULL,
  in_reply_to TEXT NOT NULL,
  refs TEXT NOT NULL,
  gm_thread_id TEXT NOT NULL,
  gm_labels TEXT NOT NULL,
  date TEXT,
  date_raw TEXT NOT NULL,
  from_name TEXT NOT NULL,
  from_addr TEXT NOT NULL,
  to_addrs TEXT NOT NULL,
  cc_addrs TEXT NOT NULL,
  subject TEXT NOT NULL,
  list_unsubscribe TEXT NOT NULL,
  list_unsubscribe_post TEXT NOT NULL,
  list_id TEXT NOT NULL,
  precedence TEXT NOT NULL,
  auto_submitted TEXT NOT NULL DEFAULT '',
  auth_results TEXT NOT NULL,
  size INTEGER NOT NULL,
  attachments TEXT NOT NULL,
  text TEXT NOT NULL,
  text_source TEXT NOT NULL,
  text_truncated INTEGER NOT NULL,
  -- Links, images and hidden text of an HTML email, as ranges of `text`: a JSON array
  -- of arrays, each with the fields of html_text.Mark in order.
  marks TEXT NOT NULL DEFAULT '[]',
  problems TEXT NOT NULL,
  -- The addresses in Reply-To. NULL in mail stored before schema 7, where nobody knows.
  reply_to TEXT,
  UNIQUE (source_id, source_offset)
);
CREATE INDEX IF NOT EXISTS idx_messages_date ON messages(date);
CREATE INDEX IF NOT EXISTS idx_messages_from ON messages(from_addr);
CREATE INDEX IF NOT EXISTS idx_messages_message_id ON messages(message_id);

-- Messages that weren't stored. The reason is "size" for one over the size limit, which
-- is never parsed, or "copy" and the message's key (message_key) for one that is stored
-- from another folder.
CREATE TABLE IF NOT EXISTS skipped (
  source_id INTEGER NOT NULL REFERENCES sources(id),
  source_offset INTEGER NOT NULL,
  size INTEGER NOT NULL,
  reason TEXT NOT NULL,
  UNIQUE (source_id, source_offset)
);

CREATE VIRTUAL TABLE IF NOT EXISTS messages_fts USING fts5(
  from_name, from_addr, subject, text,
  content='messages', content_rowid='id',
  tokenize='unicode61 remove_diacritics 2'
);
CREATE TRIGGER IF NOT EXISTS messages_fts_insert AFTER INSERT ON messages BEGIN
  INSERT INTO messages_fts(rowid, from_name, from_addr, subject, text)
  VALUES (new.id, new.from_name, new.from_addr, new.subject, new.text);
END;
CREATE TRIGGER IF NOT EXISTS messages_fts_delete AFTER DELETE ON messages BEGIN
  INSERT INTO messages_fts(messages_fts, rowid, from_name, from_addr, subject, text)
  VALUES ('delete', old.id, old.from_name, old.from_addr, old.subject, old.text);
END;

-- What plain code finds in each message (inbox/signals.py). Some signals depend
-- on the whole mailbox, such as whether the owner replied, so all of them are
-- computed again after an import. Lists are JSON arrays of reason names.
CREATE TABLE IF NOT EXISTS signals (
  message_id INTEGER PRIMARY KEY REFERENCES messages(id) ON DELETE CASCADE,
  version INTEGER NOT NULL,
  sender TEXT NOT NULL,
  sender_reasons TEXT NOT NULL,
  replied INTEGER,
  spf TEXT NOT NULL,
  dkim TEXT NOT NULL,
  dmarc TEXT NOT NULL,
  auth_warnings TEXT NOT NULL,
  lookalike_of TEXT NOT NULL,
  lookalike_reasons TEXT NOT NULL,
  account TEXT NOT NULL,
  ai_text TEXT NOT NULL
);

-- The public breach catalogue (audit/breaches.py), as it was last downloaded: only the
-- entries that name a site, and only the columns the audit shows.
CREATE TABLE IF NOT EXISTS breach_catalogue (
  id INTEGER PRIMARY KEY CHECK (id = 1),
  downloaded_at TEXT NOT NULL,
  entries INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS breaches (
  name TEXT PRIMARY KEY,
  title TEXT NOT NULL,
  domain TEXT NOT NULL,
  breached TEXT NOT NULL,
  accounts INTEGER NOT NULL,
  data TEXT NOT NULL,
  verified INTEGER NOT NULL
);

-- Entries the owner took off the list of people waiting. The key is a hash of the
-- message (see dismissal_key), so it outlives an import of a newer export.
CREATE TABLE IF NOT EXISTS dismissed (
  key TEXT PRIMARY KEY,
  dismissed_at TEXT NOT NULL
);

-- Answers that the owner is writing (replies/). The key is the answered email's
-- (message_key), so a reply outlives an import of a newer export, and goes when its
-- email does (drop_orphaned_replies).
CREATE TABLE IF NOT EXISTS replies (
  key TEXT PRIMARY KEY,
  -- The answered email's Message-ID header, to look the email up by.
  message_id TEXT NOT NULL,
  -- What the owner wanted to say, the reply as it was written from that, and as the owner
  -- left it.
  note TEXT NOT NULL,
  draft TEXT NOT NULL,
  text TEXT NOT NULL,
  -- The address the owner chose, or ''.
  to_addr TEXT NOT NULL,
  -- The model that wrote the draft, or '' when it is the note, and what to say about how
  -- it was written (replies/write.py), or ''.
  model TEXT NOT NULL,
  notice TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
"""

# One stored breach: name, title, domain, breached, accounts, data, verified.
BreachRow = tuple[str, str, str, str, int, list[str], bool]


@dataclass(frozen=True)
class Source:
    id: int
    kind: str
    path: str
    size: int
    head_sha256: str
    head_bytes: int
    offset: int
    finished: bool
    updated_at: str
    demo: bool
    uidvalidity: int


@dataclass(frozen=True)
class StoredReply:
    """An answer that the owner is writing: a row of the replies table."""

    note: str
    draft: str
    text: str
    to_addr: str
    model: str
    notice: str
    updated_at: str


@dataclass(frozen=True)
class SearchHit:
    id: int
    date: str | None
    from_name: str
    from_addr: str
    subject: str
    snippet: str


def fts_query(text: str) -> str:
    """Turn what a person typed into an FTS5 query that can't be a syntax error.

    Each word becomes a quoted phrase, so FTS5's operators (AND, NEAR, `*`, `:`,
    column filters) are read as plain words. Words are matched together.
    Control characters are dropped.
    """
    # SQLite reads a NUL as the end of the query string, so control characters go.
    cleaned = "".join(ch if ch.isprintable() or ch.isspace() else " " for ch in text)
    return " ".join('"' + word.replace('"', '""') + '"' for word in cleaned.split())


def message_key(message_id: str, from_addr: str, date_raw: str, subject: str) -> str:
    """A hash that names a message by headers that stay the same when the mailbox is
    exported and read again."""
    fields = [message_id, from_addr, date_raw, subject]
    return sha256(_json(fields).encode("utf-8")).hexdigest()


def copy_of(key: str) -> str:
    """Why a message was skipped that is stored from another folder."""
    return f"copy {key}"


class NotAStoreError(ValueError):
    """The file at the store's path is something else."""


class StoreInUseError(RuntimeError):
    """Another program, such as an import, has the store open."""


def store_files(path: Path) -> list[Path]:
    """The files of the store at `path` that exist: the database, what SQLite keeps beside
    it, and the link when `path` is one."""
    real = path.resolve()
    beside = [real.with_name(real.name + suffix) for suffix in ("-wal", "-shm", "-journal")]
    links = [path] if path.is_symlink() else []
    return [file for file in (real, *beside) if file.is_file()] + links


def delete_store(path: Path) -> None:
    """Delete the store at `path` with everything `store_files` names.

    The mail is in one file with its index, so this leaves nothing of it. A store that
    can't be read any more is deleted too, but never a file that isn't a store.
    """
    real = path.resolve()
    if real.is_file():
        _check_ours_and_unused(real)
    # The database first: if it can't be deleted, nothing has been taken from it.
    for file in store_files(path):
        try:
            file.unlink()
        except OSError as error:
            if getattr(error, "winerror", None) == _SHARING_VIOLATION:
                raise StoreInUseError(f"{file} is open in another program.") from error
            raise


def _check_ours_and_unused(real: Path) -> None:
    with open(real, "rb") as stream:
        start = stream.read(16)
    if start and start != b"SQLite format 3\0":
        raise NotAStoreError(f"{real} isn't a mail store.")
    db = sqlite3.connect(real, timeout=1.0)
    try:
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master")}
        if tables and not {"sources", "messages"} <= tables:
            raise NotAStoreError(f"{real} isn't a mail store.")
        # Only possible while nobody else has the file open. It also puts what is in the
        # -wal file into the database, and deletes that file.
        db.execute("PRAGMA journal_mode=DELETE")
    except sqlite3.OperationalError as error:
        if "locked" in str(error):
            raise StoreInUseError(f"{real} is open in another program.") from error
    except sqlite3.DatabaseError:
        pass  # Damaged, and no less the owner's mail.
    finally:
        db.close()


class InboxStore:
    """A connection to `inbox.db`. Not shared between threads."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(self.path, timeout=_BUSY_SECONDS)
        try:
            self._open()
        except BaseException:
            self._db.close()
            raise

    def _open(self) -> None:
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA journal_mode=WAL")
        # Overwrite what is deleted. Always, and not only when an email is removed: the
        # full-text index frees pages with words in them while mail is being read.
        self._db.execute("PRAGMA secure_delete=ON")
        version = self._db.execute("PRAGMA user_version").fetchone()[0]
        if version > SCHEMA_VERSION:
            raise RuntimeError(
                f"{self.path} was written by a newer Quietpost (schema {version}); "
                f"this one reads schema {SCHEMA_VERSION}."
            )
        if version == SCHEMA_VERSION:
            # Nothing to create, so opening the store never waits for a writer.
            self._db.execute("PRAGMA foreign_keys=ON")
            return
        with self._db:
            # Schema 1 had no auto_submitted column, and schemas 1 to 4 no marks. Their
            # messages keep the default; importing the file into a new store fills them.
            self._add_column("messages", "auto_submitted", "TEXT NOT NULL DEFAULT ''")
            self._add_column("messages", "marks", "TEXT NOT NULL DEFAULT '[]'")
            self._add_column("messages", "reply_to", "TEXT")
            # Schemas 1 to 3 had no demo column, and no demo either.
            self._add_column("sources", "demo", "INTEGER NOT NULL DEFAULT 0")
        self._allow_folders()
        with self._db:
            self._db.executescript(_SCHEMA)
            self._db.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
        self._db.execute("PRAGMA foreign_keys=ON")

    def _allow_folders(self) -> None:
        """Schemas 1 to 5 knew mbox files only, and SQLite can't change a CHECK, so the table
        is made again. The steps are the ones in SQLite's documentation of ALTER TABLE:
        foreign keys off, one transaction, and the new table takes the old one's name last,
        which leaves the references to it as they are."""
        columns = [row[1] for row in self._db.execute("PRAGMA table_info(sources)")]
        if not columns or "uidvalidity" in columns:
            return
        names = ", ".join(columns)
        self._db.executescript(
            f"BEGIN IMMEDIATE; CREATE TABLE sources_new {_SOURCES}"
            f"INSERT INTO sources_new ({names}) SELECT {names} FROM sources; "
            "DROP TABLE sources; ALTER TABLE sources_new RENAME TO sources; COMMIT;"
        )

    def _add_column(self, table: str, column: str, kind: str) -> None:
        """Add a column that an older schema's table doesn't have."""
        columns = {row[1] for row in self._db.execute(f"PRAGMA table_info({table})")}
        if columns and column not in columns:
            self._db.execute(f"ALTER TABLE {table} ADD COLUMN {column} {kind}")

    def close(self) -> None:
        self._db.close()

    def __enter__(self) -> InboxStore:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    @contextmanager
    def snapshot(self) -> Iterator[None]:
        """Reads inside this block all see the mailbox as the first of them did, whatever
        an import writes meanwhile. For reading only."""
        self._db.execute("BEGIN")
        try:
            yield
        finally:
            self._db.rollback()

    @property
    def db(self) -> sqlite3.Connection:
        """The connection, for callers that group writes in one transaction."""
        return self._db

    # --- Sources --------------------------------------------------------------

    def source(self, path: str) -> Source | None:
        row = self._db.execute("SELECT * FROM sources WHERE path = ?", (path,)).fetchone()
        return None if row is None else _source(row)

    def sources(self) -> list[Source]:
        """Every file or folder the store was read from."""
        return [_source(row) for row in self._db.execute("SELECT * FROM sources ORDER BY id")]

    def start_source(self, path: str, size: int, head: bytes, demo: bool = False) -> Source:
        """Register an mbox file, or update its size when it has grown. Commits."""
        self._erase_removed_mail()
        with self._db:
            self._db.execute(
                """
                INSERT INTO sources (kind, path, size, head_sha256, head_bytes, updated_at, demo)
                VALUES ('mbox', ?, ?, ?, ?, ?, ?)
                ON CONFLICT(path) DO UPDATE SET
                  size = excluded.size, head_sha256 = excluded.head_sha256,
                  head_bytes = excluded.head_bytes, finished = 0,
                  updated_at = excluded.updated_at
                """,
                (path, size, sha256(head).hexdigest(), len(head), _now(), int(demo)),
            )
        found = self.source(path)
        assert found is not None
        return found

    def start_folder(self, path: str, uidvalidity: int) -> Source:
        """Register a folder on a mail server. Commits."""
        self._erase_removed_mail()
        with self._db:
            self._db.execute(
                """
                INSERT INTO sources
                  (kind, path, size, head_sha256, head_bytes, updated_at, uidvalidity)
                VALUES ('imap', ?, 0, '', 0, ?, ?)
                """,
                (path, _now(), uidvalidity),
            )
        found = self.source(path)
        assert found is not None
        return found

    def _erase_removed_mail(self) -> None:
        """Before the first message: take the mail of an earlier file out of the database file.

        SQLite only marks the space of deleted rows as free, and the full-text index keeps
        its words, so both stay readable in the file. Done here and not on removal, so that
        it also happens when the program was stopped in between.
        """
        if self.message_count():
            return
        with self._db:
            self._db.execute("INSERT INTO messages_fts(messages_fts) VALUES ('delete-all')")
        self._db.execute("VACUUM")
        self._db.execute("PRAGMA wal_checkpoint(TRUNCATE)")

    def is_same_file(self, source: Source, size: int, head: bytes) -> bool:
        """Whether a file is the one `source` was read from, perhaps grown since."""
        return (
            size >= source.size
            and len(head) >= source.head_bytes
            and sha256(head[: source.head_bytes]).hexdigest() == source.head_sha256
        )

    def forget_source(self, source_id: int) -> None:
        """Delete a source's messages and start it again from the beginning. Commits.

        What they held leaves the file when the next source starts (_erase_removed_mail).
        """
        with self._db:
            self._db.execute("DELETE FROM messages WHERE source_id = ?", (source_id,))
            self._db.execute("DELETE FROM skipped WHERE source_id = ?", (source_id,))
            self._db.execute(
                "UPDATE sources SET offset = 0, finished = 0, updated_at = ? WHERE id = ?",
                (_now(), source_id),
            )

    def remove_source(self, source_id: int) -> None:
        """Delete a source and its messages. Commits. What they held leaves the file when
        the next source starts (_erase_removed_mail)."""
        with self._db:
            self._db.execute("DELETE FROM messages WHERE source_id = ?", (source_id,))
            self._db.execute("DELETE FROM skipped WHERE source_id = ?", (source_id,))
            self._db.execute("DELETE FROM sources WHERE id = ?", (source_id,))

    def set_size(self, source_id: int, size: int) -> None:
        """Record how many emails of a folder the store is to hold. Commits."""
        with self._db:
            self._db.execute("UPDATE sources SET size = ? WHERE id = ?", (size, source_id))

    def labels_of(self, source_id: int) -> dict[int, list[str]]:
        """The labels of each stored message of a folder, by its UID."""
        rows = self._db.execute(
            "SELECT source_offset, gm_labels FROM messages WHERE source_id = ?", (source_id,)
        )
        return {row[0]: json.loads(row[1]) for row in rows}

    def uids(self, source_id: int) -> set[int]:
        """The UIDs of a folder's messages that were stored or skipped."""
        rows = self._db.execute(
            "SELECT source_offset FROM messages WHERE source_id = ? "
            "UNION ALL SELECT source_offset FROM skipped WHERE source_id = ?",
            (source_id, source_id),
        )
        return {row[0] for row in rows}

    def set_labels(self, source_id: int, labels: dict[int, list[str]]) -> None:
        """Replace the labels of messages of a folder, by UID. Commits."""
        with self._db:
            self._db.executemany(
                "UPDATE messages SET gm_labels = ? WHERE source_id = ? AND source_offset = ?",
                ((_json(names), source_id, uid) for uid, names in labels.items()),
            )

    def remove_messages(self, gone: Mapping[int, Iterable[int]]) -> int:
        """Delete messages, by source and UID, so that nothing of them stays in the file.
        Commits. Returns how many there were.

        SQLite overwrites the rows (see _open), but the full-text index only marks its words
        as deleted. Merging the index into one piece drops them, in the same transaction, so
        that a program that is stopped can't leave them behind. FTS5 has an option for this
        too, "secure-delete", which damaged an index like this one in a test with SQLite 3.45.3.
        """
        removed = 0
        with self._db:
            for source_id, uids in gone.items():
                removed += sum(self._remove_message(source_id, uid) for uid in uids)
            if removed:
                self._db.execute("INSERT INTO messages_fts(messages_fts) VALUES ('optimize')")
        if removed:
            self._db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        return removed

    def _remove_message(self, source_id: int, uid: int) -> bool:
        """Delete a message, or the note that it was skipped. False if it wasn't stored."""
        place = (source_id, uid)
        self._db.execute("DELETE FROM skipped WHERE source_id = ? AND source_offset = ?", place)
        row = self._db.execute(
            "SELECT id, message_id, from_addr, date_raw, subject FROM messages "
            "WHERE source_id = ? AND source_offset = ?",
            place,
        ).fetchone()
        if row is None:
            return False
        self._db.execute("DELETE FROM messages WHERE id = ?", (row[0],))
        # A copy in another folder isn't one any more, so the next look at it reads it.
        self._db.execute("DELETE FROM skipped WHERE reason = ?", (copy_of(message_key(*row[1:])),))
        return True

    def is_copy(self, source_id: int, message: ParsedMessage) -> str | None:
        """The key of a message that is already stored from another folder, or None."""
        if not message.message_id:
            return None
        names = (message.message_id, message.from_addr, message.date_raw, message.subject)
        row = self._db.execute(
            "SELECT 1 FROM messages WHERE message_id = ? AND from_addr = ? AND date_raw = ? "
            "AND subject = ? AND source_id != ? LIMIT 1",
            (*names, source_id),
        ).fetchone()
        return message_key(*names) if row else None

    def set_offset(self, source_id: int, offset: int, finished: bool = False) -> None:
        """Record how far a source has been read. Part of the caller's transaction."""
        self._db.execute(
            "UPDATE sources SET offset = ?, finished = ?, updated_at = ? WHERE id = ?",
            (offset, int(finished), _now(), source_id),
        )

    # --- Messages -------------------------------------------------------------

    def add_message(self, source_id: int, offset: int, message: ParsedMessage) -> bool:
        """Insert a message; False if that position is already stored.

        Part of the caller's transaction.
        """
        cursor = self._db.execute(
            """
            INSERT OR IGNORE INTO messages (
              source_id, source_offset, message_id, in_reply_to, refs, gm_thread_id,
              gm_labels, date, date_raw, from_name, from_addr, to_addrs, cc_addrs,
              subject, list_unsubscribe, list_unsubscribe_post, list_id, precedence,
              auto_submitted, auth_results, size, attachments, text, text_source,
              text_truncated, marks, problems, reply_to
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                source_id,
                offset,
                message.message_id,
                message.in_reply_to,
                message.references,
                message.gm_thread_id,
                _json(message.gm_labels),
                message.date,
                message.date_raw,
                message.from_name,
                message.from_addr,
                _json(message.to_addrs),
                _json(message.cc_addrs),
                message.subject,
                message.list_unsubscribe,
                message.list_unsubscribe_post,
                message.list_id,
                message.precedence,
                message.auto_submitted,
                _json(message.auth_results),
                message.size,
                _json(message.attachments),
                message.text,
                message.text_source,
                int(message.text_truncated),
                _json([astuple(mark) for mark in message.marks]),
                _json(message.problems),
                _json(message.reply_to),
            ),
        )
        return cursor.rowcount == 1

    def add_skipped(self, source_id: int, offset: int, size: int, reason: str) -> bool:
        """Record a message that wasn't parsed. Part of the caller's transaction."""
        cursor = self._db.execute(
            "INSERT OR IGNORE INTO skipped (source_id, source_offset, size, reason) "
            "VALUES (?, ?, ?, ?)",
            (source_id, offset, size, reason),
        )
        return cursor.rowcount == 1

    def message_count(self) -> int:
        return int(self._db.execute("SELECT count(*) FROM messages").fetchone()[0])

    def skipped_count(self) -> int:
        """How many messages were over the size limit."""
        row = self._db.execute("SELECT count(*) FROM skipped WHERE reason = 'size'").fetchone()
        return int(row[0])

    def date_range(self, earliest: str, latest: str) -> tuple[str, str] | None:
        """The first and last date of the messages dated between the two, or None.

        A sender writes the date, so a mailbox can hold dates that can't be right.
        """
        row = self._db.execute(
            "SELECT min(date), max(date) FROM messages WHERE date BETWEEN ? AND ?",
            (earliest, latest),
        ).fetchone()
        return None if row[0] is None else (row[0], row[1])

    def get_message(self, message_id: int) -> dict[str, Any] | None:
        """One stored message, with its list fields decoded."""
        row = self._db.execute("SELECT * FROM messages WHERE id = ?", (message_id,)).fetchone()
        if row is None:
            return None
        found = dict(row)
        for name in (
            "gm_labels",
            "to_addrs",
            "cc_addrs",
            "auth_results",
            "attachments",
            "problems",
        ):
            found[name] = json.loads(found[name])
        found["marks"] = [Mark(*fields) for fields in json.loads(found["marks"])]
        found["reply_to"] = None if found["reply_to"] is None else json.loads(found["reply_to"])
        found["text_truncated"] = bool(found["text_truncated"])
        return found

    def search(self, text: str, limit: int = 20) -> list[SearchHit]:
        """Messages that contain every word in `text`, best match first."""
        query = fts_query(text)
        if not query:
            return []
        rows = self._db.execute(
            """
            SELECT m.id, m.date, m.from_name, m.from_addr, m.subject,
                   snippet(messages_fts, 3, '', '', ' … ', 16) AS snippet
            FROM messages_fts JOIN messages AS m ON m.id = messages_fts.rowid
            WHERE messages_fts MATCH ?
            ORDER BY bm25(messages_fts)
            LIMIT ?
            """,
            (query, max(1, min(limit, 200))),
        ).fetchall()
        return [
            SearchHit(
                id=row["id"],
                date=row["date"],
                from_name=row["from_name"],
                from_addr=row["from_addr"],
                subject=row["subject"],
                snippet=row["snippet"],
            )
            for row in rows
        ]

    def iter_messages(self, columns: tuple[str, ...]) -> Iterator[dict[str, Any]]:
        """Every message's `columns`, in the order they were stored, one at a time.

        List fields come back decoded. `id` is always included.
        """
        unknown = set(columns) - _COLUMNS
        if unknown:
            raise ValueError(f"no such message columns: {sorted(unknown)}")
        names = ["id", *(c for c in columns if c != "id")]
        # Rows are fetched as the caller asks for them, so memory stays near one
        # message. Don't write through this store until the loop ends.
        cursor = self._db.execute(f"SELECT {', '.join(names)} FROM messages ORDER BY id")
        try:
            for row in cursor:
                found = dict(row)
                for name in _JSON_COLUMNS & found.keys():
                    found[name] = json.loads(found[name])
                yield found
        finally:
            cursor.close()

    # --- Signals --------------------------------------------------------------

    def replace_signals(self, rows: Iterable[dict[str, Any]]) -> int:
        """Replace every stored signal with `rows`, in one transaction. Commits.

        Each row holds the columns of the signals table; list values are stored as
        JSON. Returns the number of rows written.
        """
        written = 0
        with self._db:
            self._db.execute("DELETE FROM signals")
            for row in rows:
                values = [
                    _json(row[name]) if name in _SIGNAL_LISTS else row[name]
                    for name in _SIGNAL_COLUMNS
                ]
                self._db.execute(
                    f"INSERT INTO signals ({', '.join(_SIGNAL_COLUMNS)}) "
                    f"VALUES ({', '.join('?' * len(_SIGNAL_COLUMNS))})",
                    values,
                )
                written += 1
        return written

    def get_signals(self, message_id: int) -> dict[str, Any] | None:
        """The signals stored for one message, with list fields decoded."""
        row = self._db.execute(
            "SELECT * FROM signals WHERE message_id = ?", (message_id,)
        ).fetchone()
        return None if row is None else _signals(row)

    def iter_signals(self) -> Iterator[dict[str, Any]]:
        """Every message's signals, in the order the messages were stored."""
        cursor = self._db.execute("SELECT * FROM signals ORDER BY message_id")
        try:
            for row in cursor:
                yield _signals(row)
        finally:
            cursor.close()

    def signals_state(self) -> tuple[int, int | None]:
        """How many messages have signals, and the oldest version of the rules among
        them (None when there are no signals)."""
        row = self._db.execute("SELECT count(*), min(version) FROM signals").fetchone()
        return int(row[0]), row[1]

    def owner_names(self) -> list[tuple[str, str]]:
        """The addresses that the owner's mail goes out from, each with the name on it, the
        ones used most first."""
        rows = self._db.execute(
            "SELECT m.from_addr, m.from_name FROM signals AS s JOIN messages AS m "
            "ON m.id = s.message_id WHERE s.sender = 'owner' AND m.from_addr != '' "
            "GROUP BY m.from_addr, m.from_name ORDER BY count(*) DESC, m.from_name = '', m.from_addr"
        )
        return [(row[0], row[1]) for row in rows]

    def text(self, message_id: int) -> str:
        """One message's text, or "" when there is no such message."""
        row = self._db.execute("SELECT text FROM messages WHERE id = ?", (message_id,)).fetchone()
        return "" if row is None else str(row["text"])

    # --- Dismissed entries ----------------------------------------------------

    def dismissal_key(self, message_id: int) -> str | None:
        """What names a message in the dismissed table, or None if there is no such message.

        A row id doesn't outlive an export, and SQLite can give a deleted row's id to
        another message.
        """
        row = self._db.execute(
            "SELECT message_id, from_addr, date_raw, subject FROM messages WHERE id = ?",
            (message_id,),
        ).fetchone()
        return None if row is None else message_key(*row)

    def set_dismissed(self, key: str, dismissed: bool) -> None:
        """Take an entry off the list, or put it back. Commits."""
        with self._db:
            if dismissed:
                self._db.execute(
                    "INSERT OR IGNORE INTO dismissed (key, dismissed_at) VALUES (?, ?)",
                    (key, _now()),
                )
            else:
                self._db.execute("DELETE FROM dismissed WHERE key = ?", (key,))

    def dismissed_keys(self) -> set[str]:
        return {row[0] for row in self._db.execute("SELECT key FROM dismissed")}

    # --- Replies --------------------------------------------------------------

    def save_reply(self, message: Mapping[str, Any], reply: StoredReply) -> None:
        """Keep the owner's answer to a message, in place of an earlier one. Commits."""
        with self._db:
            self._db.execute(
                "INSERT OR REPLACE INTO replies (key, message_id, note, draft, text, to_addr, "
                "model, notice, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (_key_of(message), message["message_id"], *astuple(reply)),
            )

    def get_reply(self, message: Mapping[str, Any]) -> StoredReply | None:
        row = self._db.execute(
            "SELECT note, draft, text, to_addr, model, notice, updated_at FROM replies "
            "WHERE key = ?",
            (_key_of(message),),
        ).fetchone()
        return None if row is None else StoredReply(*row)

    def delete_reply(self, message: Mapping[str, Any]) -> None:
        """Delete the answer to a message, so that nothing of it stays in the file. Commits."""
        with self._db:
            self._db.execute("DELETE FROM replies WHERE key = ?", (_key_of(message),))
        self._db.execute("PRAGMA wal_checkpoint(TRUNCATE)")

    def drop_orphaned_replies(self) -> int:
        """Delete the answers to emails that aren't stored any more. Commits.

        For the end of an import or a sync: an answer repeats what its email says.
        """
        orphans = [
            (reply["key"],)
            for reply in self._db.execute("SELECT key, message_id FROM replies").fetchall()
            if not any(
                message_key(*row) == reply["key"]
                for row in self._db.execute(
                    "SELECT message_id, from_addr, date_raw, subject FROM messages "
                    "WHERE message_id = ?",
                    (reply["message_id"],),
                )
            )
        ]
        if orphans:
            with self._db:
                self._db.executemany("DELETE FROM replies WHERE key = ?", orphans)
            self._db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        return len(orphans)

    # --- The breach catalogue -------------------------------------------------

    def replace_catalogue(self, entries: int, rows: Iterable[BreachRow]) -> None:
        """Replace the stored breach catalogue, in one transaction. Commits."""
        with self._db:
            self._db.execute("DELETE FROM breaches")
            self._db.executemany(
                "INSERT INTO breaches (name, title, domain, breached, accounts, data, verified) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                ((*row[:5], _json(row[5]), int(row[6])) for row in rows),
            )
            self._db.execute(
                "INSERT OR REPLACE INTO breach_catalogue (id, downloaded_at, entries) "
                "VALUES (1, ?, ?)",
                (_now(), entries),
            )

    def catalogue_info(self) -> dict[str, Any] | None:
        """When the catalogue was downloaded and how many entries it had, or None."""
        row = self._db.execute("SELECT downloaded_at, entries FROM breach_catalogue").fetchone()
        return None if row is None else dict(row)

    def catalogue(self) -> list[BreachRow]:
        return [
            (
                row["name"],
                row["title"],
                row["domain"],
                row["breached"],
                row["accounts"],
                json.loads(row["data"]),
                bool(row["verified"]),
            )
            for row in self._db.execute(
                "SELECT name, title, domain, breached, accounts, data, verified FROM breaches"
            )
        ]


_COLUMNS = frozenset(
    {
        "id",
        "source_id",
        "source_offset",
        "message_id",
        "in_reply_to",
        "refs",
        "gm_thread_id",
        "gm_labels",
        "date",
        "date_raw",
        "from_name",
        "from_addr",
        "to_addrs",
        "cc_addrs",
        "subject",
        "list_unsubscribe",
        "list_unsubscribe_post",
        "list_id",
        "precedence",
        "auto_submitted",
        "auth_results",
        "size",
        "attachments",
        "text",
        "text_source",
        "text_truncated",
        "problems",
    }
)
_JSON_COLUMNS = frozenset(
    {"gm_labels", "to_addrs", "cc_addrs", "auth_results", "attachments", "problems"}
)
_SIGNAL_COLUMNS = (
    "message_id",
    "version",
    "sender",
    "sender_reasons",
    "replied",
    "spf",
    "dkim",
    "dmarc",
    "auth_warnings",
    "lookalike_of",
    "lookalike_reasons",
    "account",
    "ai_text",
)
_SIGNAL_LISTS = frozenset({"sender_reasons", "auth_warnings", "lookalike_reasons", "ai_text"})


def _source(row: sqlite3.Row) -> Source:
    return Source(
        id=row["id"],
        kind=row["kind"],
        path=row["path"],
        size=row["size"],
        head_sha256=row["head_sha256"],
        head_bytes=row["head_bytes"],
        offset=row["offset"],
        finished=bool(row["finished"]),
        updated_at=row["updated_at"],
        demo=bool(row["demo"]),
        uidvalidity=row["uidvalidity"],
    )


def _signals(row: sqlite3.Row) -> dict[str, Any]:
    found = dict(row)
    for name in _SIGNAL_LISTS:
        found[name] = json.loads(found[name])
    if found["replied"] is not None:
        found["replied"] = bool(found["replied"])
    return found


def _key_of(message: Mapping[str, Any]) -> str:
    names = ("message_id", "from_addr", "date_raw", "subject")
    return message_key(*(message[name] for name in names))


def _json(value: object) -> str:
    return json.dumps(value, ensure_ascii=False)


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")
