"""Property tests for the mbox import: no input crashes it, and no split loses mail."""

from __future__ import annotations

import base64
import contextlib
import io
import itertools
import os
import re
import tempfile
from email import policy
from email.parser import BytesParser
from pathlib import Path
from unittest import mock

from hypothesis import HealthCheck, example, given, settings
from hypothesis import strategies as st

from quietpost.inbox import mime
from quietpost.inbox.mbox import NotAnMboxError, RawMessage, import_mbox, iter_mbox
from quietpost.inbox.mime import Limits, ParsedMessage, parse_message
from quietpost.inbox.store import InboxStore
from tests.unit.test_inbox import to_mbox

# HYPOTHESIS_PROFILE=long runs 3,000 examples per test instead of 100.
settings.register_profile("long", max_examples=3000)
settings.load_profile(os.environ.get("HYPOTHESIS_PROFILE", "default"))
COMMON = settings(deadline=None, suppress_health_check=[HealthCheck.too_slow])

# Lines that are hard for an mbox reader: separators, escaped separators,
# blank lines, CRLF, and headers.
_tricky_line = st.sampled_from(
    [
        b"From someone@example.com Mon Jan  1 00:00:00 2026\n",
        b">From the escaped kind\n",
        b">>From twice escaped\n",
        b"From\n",
        b"\n",
        b"\r\n",
        b"Subject: hello\n",
        b"Content-Type: multipart/mixed; boundary=x\n",
        b"--x\n",
        b"--x--\n",
    ]
)
_any_line = st.binary(max_size=80).map(lambda b: b.replace(b"\n", b"") + b"\n")
_message = st.lists(st.one_of(_tricky_line, _any_line), min_size=1, max_size=12).map(b"".join)


@COMMON
@given(st.binary(max_size=4096))
def test_parse_message_never_raises_on_bytes(raw: bytes) -> None:
    parse_message(raw)


_header_name = st.sampled_from(
    [
        "From",
        "To",
        "Cc",
        "Subject",
        "Date",
        "Message-ID",
        "Content-Type",
        "Content-Transfer-Encoding",
        "Content-Disposition",
        "List-Unsubscribe",
        "X-Gmail-Labels",
    ]
)
_header_value = st.text(max_size=60).map(lambda t: " ".join(t.splitlines()))


@COMMON
@given(
    st.lists(st.tuples(_header_name, _header_value), max_size=10),
    st.text(max_size=400),
    st.integers(min_value=1, max_value=300),
)
def test_parse_message_keeps_its_limits(
    headers: list[tuple[str, str]], body: str, max_text: int
) -> None:
    raw = "".join(f"{name}: {value}\n" for name, value in headers) + "\n" + body
    parsed = parse_message(
        raw.encode("utf-8", errors="surrogatepass"), Limits(max_text_bytes=max_text)
    )
    assert len(parsed.text.encode("utf-8", errors="surrogatepass")) <= max_text
    assert "\x00" not in parsed.text
    assert parsed.text == parsed.text.strip()
    for value in (parsed.subject, parsed.from_name, parsed.message_id, parsed.list_unsubscribe):
        assert "\n" not in value


def _read_by_line(data: bytes, limit: int) -> list[RawMessage]:
    """What iter_mbox has to find, worked out the slow and obvious way."""
    found: list[RawMessage] = []
    starts: list[int] = []
    lines = data.splitlines(keepends=True) if b"\r" not in data else data.split(b"\n")
    if b"\r" in data:
        lines = [line + b"\n" for line in lines[:-1]] + ([lines[-1]] if lines[-1] else [])
    offset = 0
    for line in lines:
        if line.startswith(b"From "):
            starts.append(offset)
        offset += len(line)
    for start, end in itertools.pairwise([*starts, len(data)]):
        body = data[start:end].partition(b"\n")[2]
        size = len(body)
        kept: bytes | None = None
        if size <= limit:
            kept = body[: -2 if body.endswith(b"\r\n") else -1] if body.endswith(b"\n") else body
            kept = b"\n".join(
                line[1:] if re.match(rb">+From ", line) else line for line in kept.split(b"\n")
            )
        found.append(RawMessage(offset=start, end=end, size=size, data=kept))
    return found


@COMMON
@given(
    st.lists(st.one_of(_tricky_line, _any_line), max_size=14).map(b"".join),
    st.integers(min_value=1, max_value=64),
    st.integers(min_value=1, max_value=120),
)
def test_where_the_blocks_fall_never_changes_a_message(data: bytes, block: int, limit: int) -> None:
    with mock.patch("quietpost.inbox.mbox._BLOCK", block):
        found = list(iter_mbox(io.BytesIO(data), max_message_bytes=limit))
    expected = _read_by_line(data, limit)
    assert found == expected
    for message in expected:
        with mock.patch("quietpost.inbox.mbox._BLOCK", block):
            assert next(iter_mbox(io.BytesIO(data), message.offset, limit)) == message


_part_header = st.sampled_from(
    [
        b"Content-Type: application/pdf; name=a.pdf",
        b"Content-Type: text/plain",
        b"Content-Type: text/html",
        b"Content-Type: message/rfc822",
        b"Content-Type: message/delivery-status",
        b"Content-Type: multipart/mixed; boundary=y",
        b"Content-Type: multipart/mixed",
        b"not a header",
        b"Content-Transfer-Encoding: base64",
        b"Content-Transfer-Encoding: 7bit",
        b"Content-Disposition: attachment; filename=a.bin",
        b"",
    ]
)
_part_body = st.one_of(
    st.binary(max_size=90).map(base64.encodebytes),
    st.sampled_from(
        [
            b"QUJD",
            b"QUJD\n\nQUJD\n",
            b"QQ==QUJD\n",
            b"QUI=\r\n",
            b"Hello, there\n\nCan you send the file?",
            b"<p>Hello</p>",
            b"one\r--x\rtwo",
            b"\r",
            b"\n\r",
            b"Caf\xc3\xa9",
        ]
    ),
)
_MIXED = b"multipart/mixed; boundary=x"
_PDF = b"Content-Type: application/pdf; name=a.pdf"
_mime_line = st.one_of(
    st.sampled_from([b"--x", b"--y", b"--x--", b"--y--", b"--z", b"", b"-- "]),
    _part_header,
    _part_body,
)


@COMMON
@given(
    st.sampled_from([b"multipart/mixed; boundary=x", b"text/plain", b"message/rfc822"]),
    st.lists(_mime_line, max_size=24),
    st.sampled_from([b"\n", b"\r\n"]),
    st.sampled_from([b"", b"", b"not a header"]),
    st.integers(min_value=1, max_value=40),
)
@example(b"text/plain", [b"Caf\xc3\xa9", b"", b"Hello, there"], b"\n", b"not a header", 1)
@example(b"multipart/mixed; boundary=x", [b"--x", b"", b"one\r--x\rtwo", b"--x--"], b"\n", b"", 1)
# Broken off before the closing boundary, with a line end as the last thing.
@example(_MIXED, [b"--x", _PDF, b"", b"QUJD\n\nQUJD\n"], b"\n", b"", 1)
@example(_MIXED, [b"--x", _PDF, b"", b"QUJD\r\n"], b"\r\n", b"", 1)
@example(_MIXED, [b"--x", _PDF, b"", b"QUJD\r"], b"\n", b"", 1)
@example(_MIXED, [b"--x", _PDF, b"", b"QUJD\n\n"], b"\n", b"", 1)
def test_the_shortcuts_never_change_what_is_stored(
    kind: bytes, lines: list[bytes], newline: bytes, separator: bytes, shortest: int
) -> None:
    raw = newline.join([b"Subject: files", b"Content-Type: " + kind, separator, *lines])
    # The same message read the plain way, with the standard library's parser and no cuts.
    whole = ParsedMessage(size=len(raw))
    message = BytesParser(policy=policy.compat32).parsebytes(raw)
    mime._read_headers(message, whole)
    mime._read_body(message, whole, Limits(), {})
    with mock.patch("quietpost.inbox.mime.MIN_CUT_BYTES", shortest):
        assert parse_message(raw) == whole


@COMMON
@given(st.lists(_message, min_size=1, max_size=8))
def test_mbox_round_trip(messages: list[bytes]) -> None:
    # A message as stored ends with a line end; the reader gives it back exactly.
    messages = [m if m.endswith(b"\n") else m + b"\n" for m in messages]
    data = to_mbox(*messages)
    found = list(iter_mbox(io.BytesIO(data)))
    assert [m.data for m in found] == messages
    assert found[-1].end == len(data)
    for earlier, later in zip(found, found[1:], strict=False):
        assert earlier.end == later.offset


@COMMON
@given(st.lists(_message, min_size=1, max_size=8), st.integers(min_value=1, max_value=4))
def test_resumed_import_equals_one_import(messages: list[bytes], batch: int) -> None:
    messages = [m if m.endswith(b"\n") else m + b"\n" for m in messages]
    with tempfile.TemporaryDirectory() as folder:
        mbox = Path(folder) / "a.mbox"
        mbox.write_bytes(to_mbox(*messages))

        with InboxStore(Path(folder) / "once.db") as once:
            import_mbox(once, mbox)
            expected = once.db.execute(
                "SELECT source_offset, text FROM messages ORDER BY source_offset"
            ).fetchall()

        def stop(done: int, total: int) -> None:
            raise KeyboardInterrupt

        with InboxStore(Path(folder) / "twice.db") as twice:
            with contextlib.suppress(KeyboardInterrupt):
                import_mbox(twice, mbox, batch_size=batch, progress=stop)
            import_mbox(twice, mbox, batch_size=batch)
            got = twice.db.execute(
                "SELECT source_offset, text FROM messages ORDER BY source_offset"
            ).fetchall()
        assert [tuple(r) for r in got] == [tuple(r) for r in expected]
        assert len(got) == len(messages)


@COMMON
@given(st.binary(max_size=2048))
def test_import_never_crashes_on_any_file(data: bytes) -> None:
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "a.mbox"
        path.write_bytes(data)
        with InboxStore(Path(folder) / "inbox.db") as store:
            try:
                import_mbox(store, path)
            except NotAnMboxError:
                assert not data.lstrip(b"\r\n").startswith(b"From ")


@COMMON
@given(st.binary(max_size=2048))
def test_import_never_crashes_on_any_mbox(data: bytes) -> None:
    # Unlike random bytes, a file that starts with "From " reaches the parser.
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "a.mbox"
        path.write_bytes(b"From x\n" + data)
        with InboxStore(Path(folder) / "inbox.db") as store:
            assert import_mbox(store, path).finished
            assert store.message_count() + store.skipped_count() >= 1


_raw_value = st.binary(max_size=60).map(lambda b: b.replace(b"\n", b"").replace(b"\r", b""))


@COMMON
@given(st.lists(st.tuples(_header_name, _raw_value), max_size=8), st.binary(max_size=500))
def test_messages_with_raw_8bit_headers_are_stored(
    headers: list[tuple[str, bytes]], body: bytes
) -> None:
    message = b"".join(name.encode() + b": " + value + b"\n" for name, value in headers)
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "a.mbox"
        path.write_bytes(to_mbox(message + b"\n" + body))
        with InboxStore(Path(folder) / "inbox.db") as store:
            assert import_mbox(store, path).added == 1


# Text a header can hold on one line: no control characters, lone surrogates or
# line separators, and no "=?", which starts an RFC 2047 encoded word.
_one_line = st.text(st.characters(exclude_categories=("Cc", "Cs", "Zl", "Zp")), max_size=60)


@COMMON
@given(_one_line.filter(lambda text: "=?" not in text))
def test_any_subject_in_raw_utf8_comes_back(subject: str) -> None:
    parsed = parse_message(f"Subject: {subject}\n\nbody".encode())
    assert parsed.subject == " ".join(subject.split())


@COMMON
@given(_one_line)
def test_an_encoded_display_name_never_changes_the_address(name: str) -> None:
    word = "=?UTF-8?B?" + base64.b64encode(name.encode()).decode() + "?="
    parsed = parse_message(f"From: {word} <attacker@evil.example>\n\nbody".encode())
    assert parsed.from_addr == "attacker@evil.example"
    assert parsed.from_name == " ".join(name.split())


@COMMON
@given(st.text(max_size=40))
def test_search_never_raises(typed: str) -> None:
    with tempfile.TemporaryDirectory() as folder, InboxStore(Path(folder) / "i.db") as store:
        store.search(typed)
