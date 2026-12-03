"""Import an mbox file, such as a Google Takeout export, into the mail store.

The file is opened read-only and read where it is, one message at a time, so
memory use stays near one message whatever the file's size. Progress is saved
with each batch, so an import that stops resumes where it stopped, and importing
the same file again adds nothing.

Messages are split the way Python's `mailbox.mbox` splits them: at every line
that starts with "From ". Lines that start with ">From ", ">>From " and so on
lose one ">", as in the mboxrd format Takeout writes.
"""

from __future__ import annotations

import os
import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO

from quietpost.inbox.mime import Limits, parse_message
from quietpost.inbox.store import InboxStore

# Bytes hashed to tell whether a file at a known path is still the same file.
HEAD_BYTES = 64 * 1024
# Lines are read in pieces of this size, so a line with no end can't fill memory.
_CHUNK = 64 * 1024
_ESCAPED_FROM = re.compile(rb">+From ")


class NotAnMboxError(ValueError):
    """The file doesn't start with an mbox "From " line."""


@dataclass(frozen=True)
class RawMessage:
    """One message as it sits in the file."""

    offset: int  # where its "From " line starts
    end: int  # where the next message's "From " line starts, or the file's end
    size: int  # bytes after the "From " line, up to `end`
    data: bytes | None  # None when `size` is over the limit


@dataclass
class ImportResult:
    path: str
    added: int = 0
    already_stored: int = 0
    skipped_too_large: int = 0
    with_problems: int = 0
    resumed_from: int = 0
    restarted: bool = False
    finished: bool = False


def iter_mbox(
    stream: BinaryIO, start: int = 0, max_message_bytes: int = Limits().max_message_bytes
) -> Iterator[RawMessage]:
    """Yield each message from `start`, which is 0 or a message's offset."""
    stream.seek(start)
    pos = start
    at_line_start = True
    offset: int | None = None
    body = bytearray()
    size = 0
    too_large = False
    in_from_line = False

    def finish(end: int) -> RawMessage:
        assert offset is not None
        data = None
        if not too_large:
            # The blank line before the next "From " line separates messages.
            if body.endswith(b"\r\n"):
                del body[-2:]
            elif body.endswith(b"\n"):
                del body[-1:]
            data = bytes(body)
        return RawMessage(offset=offset, end=end, size=size, data=data)

    while True:
        line = stream.readline(_CHUNK)
        if not line:
            break
        length = len(line)
        starts_line = at_line_start
        at_line_start = line.endswith(b"\n")
        if starts_line and line.startswith(b"From "):
            if offset is not None:
                yield finish(pos)
            offset, body, size, too_large = pos, bytearray(), 0, False
            in_from_line = not at_line_start
        elif in_from_line:
            # The rest of a "From " line longer than one chunk.
            in_from_line = not at_line_start
        elif offset is not None:
            size += len(line)
            if too_large:
                pass
            elif size > max_message_bytes:
                too_large, body = True, bytearray()
            else:
                if starts_line and _ESCAPED_FROM.match(line):
                    line = line[1:]
                body += line
        pos += length
    if offset is not None:
        yield finish(pos)


def import_mbox(
    store: InboxStore,
    path: str | Path,
    limits: Limits | None = None,
    batch_size: int = 500,
    progress: Callable[[int, int], None] | None = None,
) -> ImportResult:
    """Import `path` into `store`, resuming an earlier import of the same file.

    A file at a known path whose start changed, or which got smaller, is
    treated as a different file: its earlier messages are removed and it is read
    from the start. A file that only grew is read on from where it stopped.
    """
    limits = limits or Limits()
    resolved = str(Path(path).resolve())
    with open(resolved, "rb") as stream:
        size = os.fstat(stream.fileno()).st_size
        head = stream.read(HEAD_BYTES)
        if head.lstrip(b"\r\n")[:5] != b"From ":
            raise NotAnMboxError(f"{resolved} isn't an mbox file: it doesn't start with 'From '")

        result = ImportResult(path=resolved)
        known = store.source(resolved)
        if known is not None and not store.is_same_file(known, size, head):
            store.forget_source(known.id)
            result.restarted = True
            known = None
        if known is not None and known.finished and size == known.size:
            result.resumed_from = known.offset
            result.finished = True
            return result
        source = store.start_source(resolved, size, head)
        start = 0 if result.restarted else source.offset
        result.resumed_from = start

        pending = 0
        end = start
        db = store.db
        try:
            for raw in iter_mbox(stream, start, limits.max_message_bytes):
                end = raw.end
                if raw.data is None:
                    if store.add_skipped(source.id, raw.offset, raw.size, "size"):
                        result.skipped_too_large += 1
                else:
                    parsed = parse_message(raw.data, limits)
                    if store.add_message(source.id, raw.offset, parsed):
                        result.added += 1
                        if parsed.problems:
                            result.with_problems += 1
                    else:
                        result.already_stored += 1
                pending += 1
                if pending >= batch_size:
                    store.set_offset(source.id, end)
                    db.commit()
                    pending = 0
                    if progress:
                        progress(end, size)
            store.set_offset(source.id, end, finished=True)
            db.commit()
        except BaseException:
            # Keep what was committed; drop the batch in progress.
            db.rollback()
            raise
        result.finished = True
        if progress:
            progress(end, size)
        return result
