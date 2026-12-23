"""Import an mbox file, such as a Google Takeout export, into the mail store.

The file is opened read-only and read where it is, a block at a time, so memory
use stays near one block and one message whatever the file's size. Progress is saved
with each batch, so an import that stops resumes where it stopped, and importing
the same file again adds nothing.

Messages are split the way Python's `mailbox.mbox` splits them: at every line
that starts with "From ". Lines that start with ">From ", ">>From " and so on
lose one ">", as in the mboxrd format Takeout writes.
"""

from __future__ import annotations

import os
import re
import signal
import threading
from collections import deque
from collections.abc import Callable, Generator, Iterator
from concurrent.futures import BrokenExecutor, Future, ProcessPoolExecutor
from contextlib import closing, suppress
from dataclasses import dataclass, replace
from multiprocessing import get_context, parent_process
from pathlib import Path
from typing import BinaryIO

from quietpost.inbox.mime import Limits, ParsedMessage, parse_message
from quietpost.inbox.store import InboxStore

# Bytes hashed to tell whether a file at a known path is still the same file.
HEAD_BYTES = 64 * 1024
# The file is searched in blocks of this size.
_BLOCK = 4 * 1024 * 1024
# A "From " line is read in pieces of this size, so one with no end can't fill memory.
_CHUNK = 64 * 1024
_SEPARATOR = b"\nFrom "
# Begins with a fixed text, which makes the search for it quick.
_ESCAPED_FROM = re.compile(rb"\n>(>*From )")
# What one worker process reads and parses at a time: up to so many messages, or about so
# many bytes, or one longer message.
_BATCH_MESSAGES = 200
_BATCH_BYTES = 2 * 1024 * 1024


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
    for offset, end, window, base in _find_messages(stream, start):
        yield _message(stream, window, base, offset, end, max_message_bytes)


def _find_messages(stream: BinaryIO, start: int) -> Iterator[tuple[int, int, bytes, int]]:
    """Where each message begins and ends, with a piece of the file that may hold it and
    the offset of that piece.

    The file is searched a block at a time instead of read line by line: in a mailbox
    of several gigabytes nearly every line belongs to an attachment.
    """
    offset: int | None = None
    pos = start
    # A message can begin right at `start`, as if a line had ended before it.
    carry = b"\n"
    while True:
        # Whoever takes a message may move the stream, so each block says where it starts.
        stream.seek(pos)
        block = stream.read(_BLOCK)
        if not block:
            break
        window, base = carry + block, pos - len(carry)
        at = window.find(_SEPARATOR)
        while at != -1:
            found = base + at + 1
            if offset is not None:
                yield offset, found, window, base
            offset = found
            at = window.find(_SEPARATOR, at + 1)
        pos += len(block)
        # One byte short of a separator, so one that lies across two blocks is found once.
        carry = window[1 - len(_SEPARATOR) :]
    if offset is not None:
        yield offset, pos, b"", pos


def _message(
    stream: BinaryIO, window: bytes, base: int, offset: int, end: int, max_message_bytes: int
) -> RawMessage:
    """The message from `offset` to `end`: from `window`, which starts at `base`, when it
    is all there, else read from the stream."""
    data: bytes | None
    if offset >= base and end <= base + len(window):
        data = window[offset - base : end - base].partition(b"\n")[2]
        size = len(data)
    else:
        stream.seek(offset)
        body = offset
        while body < end:
            line = stream.readline(min(_CHUNK, end - body))
            body += len(line)
            if not line or line.endswith(b"\n"):
                break
        size = end - body
        data = stream.read(size) if size <= max_message_bytes else None
    if data is None or size > max_message_bytes:
        return RawMessage(offset=offset, end=end, size=size, data=None)
    # The blank line before the next "From " line separates messages.
    if data.endswith(b"\r\n"):
        data = data[:-2]
    elif data.endswith(b"\n"):
        data = data[:-1]
    if b">From " in data:
        data = _ESCAPED_FROM.sub(rb"\n\1", b"\n" + data)[1:]
    return RawMessage(offset=offset, end=end, size=size, data=data)


# --- Parsing in other processes -----------------------------------------------------

# A message's place in the file, with its size and what was parsed from it, or None for a
# message over the size limit.
_Read = tuple[RawMessage, ParsedMessage | None]


def _read_batch(stream: BinaryIO, places: list[tuple[int, int]], limits: Limits) -> list[_Read]:
    """Read and parse messages that follow one another in the file."""
    first, last = places[0][0], places[-1][1]
    window = b""
    if last - first <= 2 * _BATCH_BYTES:
        stream.seek(first)
        window = stream.read(last - first)
    found: list[_Read] = []
    for offset, end in places:
        raw = _message(stream, window, first, offset, end, limits.max_message_bytes)
        parsed = None if raw.data is None else parse_message(raw.data, limits)
        # The text of the message has done its work, and would only be sent back.
        found.append((replace(raw, data=None), parsed))
    return found


def _read_batch_of_file(
    path: str, places: list[tuple[int, int]], limits: Limits
) -> list[_Read]:
    """What a worker process runs. It opens the file itself, so that no mail is sent to it."""
    with open(path, "rb") as stream:
        for offset, _ in places:
            stream.seek(offset)
            if stream.read(5) != b"From ":
                raise OSError(f"{path} isn't the file that was being read")
        return _read_batch(stream, places, limits)


def _start_worker() -> None:
    """Run in each worker process before its first batch."""
    # Ctrl+C reaches every process of a terminal. Only the import has to act on it.
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    threading.Thread(target=_end_with_the_import, daemon=True).start()


def _end_with_the_import() -> None:
    """End this process when the one that started it is gone. A worker whose import was
    killed would otherwise wait for its next batch for ever."""
    importing = parent_process()
    if importing:
        importing.join()
        os._exit(1)


def _read_all(
    stream: BinaryIO, path: str, start: int, limits: Limits, workers: int
) -> Generator[_Read]:
    """Each message from `start` on, parsed, in the order of the file.

    With more than one worker, that many other processes read and parse the messages, and
    this one only finds where each begins. The results are the same.
    """
    if workers <= 1:
        for raw in iter_mbox(stream, start, limits.max_message_bytes):
            yield raw, None if raw.data is None else parse_message(raw.data, limits)
        return
    # "spawn" is the only way on Windows, and safe wherever threads are running.
    pool = ProcessPoolExecutor(workers, get_context("spawn"), initializer=_start_worker)
    waiting: deque[tuple[list[tuple[int, int]], Future[list[_Read]] | None]] = deque()

    def send(places: list[tuple[int, int]]) -> None:
        future = None
        # Without workers, results() reads the batch.
        with suppress(BrokenExecutor, OSError):
            future = pool.submit(_read_batch_of_file, path, places, limits)
        waiting.append((places, future))

    def results() -> list[_Read]:
        places, future = waiting.popleft()
        if future:
            # A worker can be killed, or fail to start, for want of memory perhaps.
            with suppress(BrokenExecutor, OSError):
                return future.result()
        return _read_batch(stream, places, limits)

    try:
        places: list[tuple[int, int]] = []
        for offset, end, _, _ in _find_messages(stream, start):
            if places and (
                len(places) >= _BATCH_MESSAGES or end - places[0][0] > _BATCH_BYTES
            ):
                send(places)
                places = []
            places.append((offset, end))
            # Enough to keep every worker busy, and a bound on what is held in memory.
            while len(waiting) > 2 * workers:
                yield from results()
        if places:
            send(places)
        while waiting:
            yield from results()
    finally:
        pool.shutdown(cancel_futures=True)


def import_mbox(
    store: InboxStore,
    path: str | Path,
    limits: Limits | None = None,
    batch_size: int = 500,
    progress: Callable[[int, int], None] | None = None,
    demo: bool = False,
    workers: int = 1,
) -> ImportResult:
    """Import `path` into `store`, resuming an earlier import of the same file.

    A file at a known path whose start changed, or which got smaller, is
    treated as a different file: its earlier messages are removed and it is read
    from the start. A file that only grew is read on from where it stopped.
    `demo` marks the made-up mailbox of `quietpost demo`, so it is never shown as real.
    `workers` is how many processes parse the messages. They take a moment to start, so
    more than one is worth it for a large file only.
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
        source = store.start_source(resolved, size, head, demo)
        start = 0 if result.restarted else source.offset
        result.resumed_from = start

        pending = 0
        end = start
        db = store.db
        try:
            # Closed however the loop ends, so that no worker outlives the import.
            with closing(_read_all(stream, resolved, start, limits, workers)) as found:
                for raw, parsed in found:
                    end = raw.end
                    if parsed is None:
                        if store.add_skipped(source.id, raw.offset, raw.size, "size"):
                            result.skipped_too_large += 1
                    elif store.add_message(source.id, raw.offset, parsed):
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
