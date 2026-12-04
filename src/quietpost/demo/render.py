"""Write email messages and mbox files as bytes, the same bytes on every run.

The email package isn't used to write: its output has changed between Python
versions (header folding, for one), and a seed has to give the same bytes on
every Python the project supports. Bodies are encoded with `binascii` and
`base64`, whose output is fixed by the RFCs they implement.
"""

from __future__ import annotations

import base64
import binascii
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

_DAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
# A display name holding one of these needs quotes (RFC 5322 "specials").
_SPECIALS = frozenset('()<>[]:;@\\,."')
# mboxrd: a line that starts with "From ", after any number of ">", gets one more ">".
_FROM_LINE = re.compile(rb"^(>*From )", re.MULTILINE)
# UTF-8 bytes per RFC 2047 encoded word, so each word stays under 75 characters.
_WORD_BYTES = 30


@dataclass(frozen=True)
class Address:
    name: str
    addr: str

    @property
    def domain(self) -> str:
        return self.addr.rsplit("@", 1)[1]


def month_name(month: int) -> str:
    return _MONTHS[month - 1]


def rfc5322_date(when: datetime) -> str:
    """A Date header value, such as "Tue, 03 Nov 2026 09:15:00 +0530"."""
    offset = when.utcoffset() or timedelta(0)
    minutes = int(offset.total_seconds()) // 60
    sign = "+" if minutes >= 0 else "-"
    hours, mins = divmod(abs(minutes), 60)
    return (
        f"{_DAYS[when.weekday()]}, {when.day:02d} {_MONTHS[when.month - 1]} {when.year} "
        f"{when.hour:02d}:{when.minute:02d}:{when.second:02d} {sign}{hours:02d}{mins:02d}"
    )


def from_line_date(when: datetime) -> str:
    """The date on an mbox "From " line, in UTC: "Tue Nov 03 09:15:00 +0000 2026"."""
    u = when.astimezone(UTC)
    return (
        f"{_DAYS[u.weekday()]} {_MONTHS[u.month - 1]} {u.day:02d} "
        f"{u.hour:02d}:{u.minute:02d}:{u.second:02d} +0000 {u.year}"
    )


def encoded_words(text: str) -> str:
    """`text` as RFC 2047 encoded words, or unchanged when it is ASCII."""
    if text.isascii():
        return text
    words: list[bytes] = []
    chunk = b""
    for ch in text:
        piece = ch.encode("utf-8")
        if chunk and len(chunk) + len(piece) > _WORD_BYTES:
            words.append(chunk)
            chunk = b""
        chunk += piece
    words.append(chunk)
    return " ".join(f"=?UTF-8?B?{base64.b64encode(w).decode('ascii')}?=" for w in words)


def format_address(address: Address, raw_utf8: bool = False) -> str:
    """An address for a header. A name that isn't ASCII is encoded (RFC 2047), or
    written as raw UTF-8 (RFC 6532) when `raw_utf8` is set."""
    name, addr = address.name, address.addr
    if not name:
        return addr
    if not name.isascii() and not raw_utf8:
        return f"{encoded_words(name)} <{addr}>"
    if any(ch in _SPECIALS for ch in name):
        escaped = name.replace("\\", "\\\\").replace('"', '\\"')
        return f'"{escaped}" <{addr}>'
    return f"{name} <{addr}>"


def header(name: str, value: str, width: int = 78) -> str:
    """One header, folded at spaces so lines stay within `width` where they can."""
    rest = f"{name}: {value}"
    lines: list[str] = []
    while len(rest) > width:
        # Never break inside the name, nor at the space that starts a continuation.
        first = len(name) + 2 if not lines else 1
        cut = rest.rfind(" ", first, width + 1)
        if cut == -1:
            cut = rest.find(" ", width + 1)
            if cut == -1:
                break
        lines.append(rest[:cut])
        rest = rest[cut:]
    lines.append(rest)
    return "\n".join(lines) + "\n"


@dataclass(frozen=True)
class Attachment:
    name: str
    content_type: str
    data: bytes


@dataclass
class Body:
    """What a message holds: a plain part, an HTML part, or both, and attachments."""

    text: str | None
    html: str | None
    # "7bit", "8bit", "quoted-printable" or "base64", for the text parts.
    encoding: str = "quoted-printable"
    attachments: Sequence[Attachment] = field(default_factory=tuple)


def _encode(text: str, encoding: str) -> str:
    data = text.encode("utf-8")
    if encoding == "base64":
        return base64.encodebytes(data).decode("ascii")
    if encoding == "quoted-printable":
        return binascii.b2a_qp(data, istext=True).decode("ascii") + "\n"
    return text + "\n"


def _text_part(subtype: str, text: str, encoding: str) -> str:
    if encoding in ("7bit", "8bit") and not text.isascii():
        encoding = "8bit"
    return (
        f"Content-Type: text/{subtype}; charset=UTF-8\n"
        f"Content-Transfer-Encoding: {encoding}\n\n" + _encode(text, encoding)
    )


def _attachment_part(attachment: Attachment) -> str:
    return (
        f'Content-Type: {attachment.content_type}; name="{attachment.name}"\n'
        f'Content-Disposition: attachment; filename="{attachment.name}"\n'
        "Content-Transfer-Encoding: base64\n\n"
        + base64.encodebytes(attachment.data).decode("ascii")
    )


def _multipart(subtype: str, boundary: str, parts: list[str]) -> str:
    inner = "".join(f"--{boundary}\n{part}" for part in parts)
    return f'Content-Type: multipart/{subtype}; boundary="{boundary}"\n\n{inner}--{boundary}--\n'


def body_text(body: Body, boundaries: tuple[str, str]) -> str:
    """The Content-Type header onward: every header after it is the part's own."""
    texts: list[str] = []
    if body.text is not None:
        texts.append(_text_part("plain", body.text, body.encoding))
    if body.html is not None:
        html_encoding = "base64" if body.encoding == "base64" else "quoted-printable"
        texts.append(_text_part("html", body.html, html_encoding))
    if not texts:
        raise ValueError("a message needs a plain or an HTML part")
    main = texts[0] if len(texts) == 1 else _multipart("alternative", boundaries[0], texts)
    if not body.attachments:
        return main
    parts = [main] + [_attachment_part(a) for a in body.attachments]
    return _multipart("mixed", boundaries[1], parts)


def message_bytes(
    headers: Sequence[tuple[str, str]], body: Body, boundaries: tuple[str, str]
) -> bytes:
    """A whole message: `headers` in order, then MIME-Version and the body."""
    lines = "".join(header(name, value) for name, value in headers)
    lines += "MIME-Version: 1.0\n" + body_text(body, boundaries)
    return lines.encode("utf-8")


def mbox_entry(from_line: str, message: bytes) -> bytes:
    """One mboxrd entry: the "From " line, the escaped message and a blank line."""
    if not message.endswith(b"\n"):
        message += b"\n"
    return b"From " + from_line.encode("ascii") + b"\n" + _FROM_LINE.sub(rb">\1", message) + b"\n"
