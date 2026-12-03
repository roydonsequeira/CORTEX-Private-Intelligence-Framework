"""The mail store: one SQLite database, `inbox.db`, with a full-text index.

What it keeps, and why, is in docs/design/inbox.md. Each message is keyed by
where it came from (a source and a position in it), so importing the same file
again adds nothing.
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from typing import Any

from quietpost.inbox.mime import ParsedMessage

SCHEMA_VERSION = 1

_SCHEMA = """
CREATE TABLE IF NOT EXISTS sources (
  id INTEGER PRIMARY KEY,
  kind TEXT NOT NULL CHECK (kind IN ('mbox')),
  path TEXT NOT NULL UNIQUE,
  size INTEGER NOT NULL,
  -- The SHA-256 of the file's first head_bytes bytes, to tell a file that grew
  -- from one that was replaced.
  head_sha256 TEXT NOT NULL,
  head_bytes INTEGER NOT NULL,
  offset INTEGER NOT NULL DEFAULT 0,
  finished INTEGER NOT NULL DEFAULT 0,
  updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS messages (
  id INTEGER PRIMARY KEY,
  source_id INTEGER NOT NULL REFERENCES sources(id),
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
  auth_results TEXT NOT NULL,
  size INTEGER NOT NULL,
  attachments TEXT NOT NULL,
  text TEXT NOT NULL,
  text_source TEXT NOT NULL,
  text_truncated INTEGER NOT NULL,
  problems TEXT NOT NULL,
  UNIQUE (source_id, source_offset)
);
CREATE INDEX IF NOT EXISTS idx_messages_date ON messages(date);
CREATE INDEX IF NOT EXISTS idx_messages_from ON messages(from_addr);
CREATE INDEX IF NOT EXISTS idx_messages_message_id ON messages(message_id);

-- Messages over the size limit: counted and placed, never parsed.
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
"""


@dataclass(frozen=True)
class Source:
    id: int
    path: str
    size: int
    head_sha256: str
    head_bytes: int
    offset: int
    finished: bool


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


class InboxStore:
    """A connection to `inbox.db`. Not shared between threads."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(self.path)
        try:
            self._open()
        except BaseException:
            self._db.close()
            raise

    def _open(self) -> None:
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute("PRAGMA foreign_keys=ON")
        version = self._db.execute("PRAGMA user_version").fetchone()[0]
        if version > SCHEMA_VERSION:
            raise RuntimeError(
                f"{self.path} was written by a newer Quietpost (schema {version}); "
                f"this one reads schema {SCHEMA_VERSION}."
            )
        with self._db:
            self._db.executescript(_SCHEMA)
            self._db.execute(f"PRAGMA user_version={SCHEMA_VERSION}")

    def close(self) -> None:
        self._db.close()

    def __enter__(self) -> InboxStore:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    @property
    def db(self) -> sqlite3.Connection:
        """The connection, for callers that group writes in one transaction."""
        return self._db

    # --- Sources --------------------------------------------------------------

    def source(self, path: str) -> Source | None:
        row = self._db.execute("SELECT * FROM sources WHERE path = ?", (path,)).fetchone()
        if row is None:
            return None
        return Source(
            id=row["id"],
            path=row["path"],
            size=row["size"],
            head_sha256=row["head_sha256"],
            head_bytes=row["head_bytes"],
            offset=row["offset"],
            finished=bool(row["finished"]),
        )

    def start_source(self, path: str, size: int, head: bytes) -> Source:
        """Register an mbox file, or update its size when it has grown. Commits."""
        with self._db:
            self._db.execute(
                """
                INSERT INTO sources (kind, path, size, head_sha256, head_bytes, updated_at)
                VALUES ('mbox', ?, ?, ?, ?, ?)
                ON CONFLICT(path) DO UPDATE SET
                  size = excluded.size, head_sha256 = excluded.head_sha256,
                  head_bytes = excluded.head_bytes, finished = 0,
                  updated_at = excluded.updated_at
                """,
                (path, size, sha256(head).hexdigest(), len(head), _now()),
            )
        found = self.source(path)
        assert found is not None
        return found

    def is_same_file(self, source: Source, size: int, head: bytes) -> bool:
        """Whether a file is the one `source` was read from, perhaps grown since."""
        return (
            size >= source.size
            and len(head) >= source.head_bytes
            and sha256(head[: source.head_bytes]).hexdigest() == source.head_sha256
        )

    def forget_source(self, source_id: int) -> None:
        """Delete a source's messages and start it again from the beginning. Commits."""
        with self._db:
            self._db.execute("DELETE FROM messages WHERE source_id = ?", (source_id,))
            self._db.execute("DELETE FROM skipped WHERE source_id = ?", (source_id,))
            self._db.execute(
                "UPDATE sources SET offset = 0, finished = 0, updated_at = ? WHERE id = ?",
                (_now(), source_id),
            )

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
              auth_results, size, attachments, text, text_source, text_truncated, problems
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
                _json(message.auth_results),
                message.size,
                _json(message.attachments),
                message.text,
                message.text_source,
                int(message.text_truncated),
                _json(message.problems),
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
        return int(self._db.execute("SELECT count(*) FROM skipped").fetchone()[0])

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


def _json(value: object) -> str:
    return json.dumps(value, ensure_ascii=False)


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")
