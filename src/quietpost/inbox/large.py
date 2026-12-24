"""Read a large email from a mail server without its attachments.

Most of a mailbox is attachments, of which the store keeps only the names and sizes. A
server can describe the parts of an email, and hand them over one by one. So this asks for
the headers of every part and the contents of the ones that hold text, and puts them
together as the same email with the other contents cut out. The parser then reads it like
any other.

Whenever the server's description doesn't fit what the parser sees, `read_large` gives up
and the caller reads the whole email.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from email import policy
from email.message import Message
from email.parser import BytesHeaderParser

from quietpost.inbox.imap import Value, number
from quietpost.inbox.mime import Limits, ParsedMessage, is_listed_as_attachment, parse_message

# Contents of at least this many bytes stay on the server.
_WORTH_LEAVING = 16 * 1024
# Below this much saved, one request for the whole email is quicker.
_WORTH_THE_WORK = 64 * 1024
# Each item makes the command longer, and servers take about 8,000 bytes.
_ITEMS_AT_ONCE = 100

# Asks the server for items of one email. Empty when it doesn't hand them over.
Ask = Callable[[Sequence[str]], Mapping[str, Value]]


class _GiveUpError(Exception):
    """Read the whole email instead."""


@dataclass
class _Part:
    # Its number, such as "2.1". "" for the email itself.
    section: str
    # "text", "image", "multipart" and so on, in lower case.
    kind: str
    subtype: str
    encoding: str = ""
    size: int = 0
    attached: bool = False
    parts: list[_Part] = field(default_factory=list)

    @property
    def stays(self) -> bool:
        """Whether its contents are left on the server."""
        if self.parts or self.size < _WORTH_LEAVING:
            return False
        return self.kind != "text" or self.attached

    def leaves(self) -> Iterator[_Part]:
        """The parts with contents, in the order of the email."""
        if not self.parts:
            yield self
        for part in self.parts:
            yield from part.leaves()

    def inside(self) -> Iterator[_Part]:
        for part in self.parts:
            yield part
            yield from part.inside()


def read_large(
    ask: Ask, structure: Value, size: int, limits: Limits | None = None
) -> ParsedMessage | None:
    """The email whose BODYSTRUCTURE is `structure`, or None to read it whole."""
    limits = limits or Limits()
    try:
        email = _described(structure, limits)
        leaves = list(email.leaves())
        if sum(leaf.size for leaf in leaves if leaf.stays) < _WORTH_THE_WORK:
            return None
        got = _fetched(ask, email, leaves)
    except _GiveUpError:
        return None
    try:
        sizes = _attachment_sizes(leaves, got)
        raw = _put_together(email, got["BODY[HEADER]"], got)
    except Exception:
        # The sender writes the headers, and some make the standard library raise. One such
        # email mustn't stop every sync at the same place.
        return None
    if len(raw) > limits.max_message_bytes:
        return None
    parsed = parse_message(raw, limits)
    parsed.attachments = [
        (name, seen if known is None else known)
        for (name, seen), known in zip(parsed.attachments, sizes, strict=False)
    ]
    parsed.size = size
    return parsed


def _described(structure: Value, limits: Limits) -> _Part:
    """The email as the server describes it (RFC 9051, 7.5.2)."""
    seen = 0

    def part(value: Value, section: str, depth: int) -> _Part:
        nonlocal seen
        seen += 1
        if not isinstance(value, list) or depth > limits.max_depth or seen > limits.max_parts:
            raise _GiveUpError
        inner = 0
        while inner < len(value) and isinstance(value[inner], list):
            inner += 1
        if inner:
            prefix = f"{section}." if section else ""
            parts = [part(value[i], f"{prefix}{i + 1}", depth + 1) for i in range(inner)]
            return _Part(section, "multipart", _word(value, inner), parts=parts)
        kind, subtype = _word(value, 0), _word(value, 1)
        size = number(value[6]) if len(value) > 6 else None
        if size is None or (kind == "message" and subtype != "rfc822"):
            raise _GiveUpError
        disposition = value[9] if kind == "text" and len(value) > 9 else None
        attached = isinstance(disposition, list) and _word(disposition, 0) == "attachment"
        return _Part(section, kind, subtype, _word(value, 5, needed=False), size, attached)

    email = part(structure, "", 0)
    if not email.parts:
        raise _GiveUpError
    return email


def _word(values: list[Value], place: int, needed: bool = True) -> str:
    value = values[place] if place < len(values) else None
    if isinstance(value, bytes):
        return value.decode("ascii", "replace").lower()
    if needed:
        raise _GiveUpError
    return ""


def _fetched(ask: Ask, email: _Part, leaves: list[_Part]) -> dict[str, bytes]:
    items = ["BODY[HEADER]"]
    items += [f"BODY[{part.section}.MIME]" for part in email.inside()]
    items += [f"BODY[{leaf.section}]" for leaf in leaves if not leaf.stays]
    got: dict[str, bytes] = {}
    for start in range(0, len(items), _ITEMS_AT_ONCE):
        wanted = items[start : start + _ITEMS_AT_ONCE]
        answer = ask(wanted)
        for item in wanted:
            contents = answer.get(item)
            if not isinstance(contents, bytes):
                raise _GiveUpError
            got[item] = contents
    return got


def _attachment_sizes(leaves: list[_Part], got: dict[str, bytes]) -> list[int | None]:
    """For each attachment that the parser will list, its size when it stayed on the server."""
    sizes: list[int | None] = []
    for leaf in leaves:
        listed = is_listed_as_attachment(_headers(got[f"BODY[{leaf.section}.MIME]"]))
        if leaf.stays and not listed:
            # The server calls it something else than the parser does, and its text is missing.
            raise _GiveUpError
        if listed:
            sizes.append(_decoded_size(leaf) if leaf.stays else None)
    return sizes


def _decoded_size(leaf: _Part) -> int:
    """About how large the attachment is. The server says how long its encoded form is, and
    base64 comes in lines of 76 letters, which stand for 57 bytes, and a line break."""
    return leaf.size * 57 // 78 if leaf.encoding == "base64" else leaf.size


def _headers(raw: bytes) -> Message:
    return BytesHeaderParser(policy=policy.compat32).parsebytes(raw)


def _put_together(part: _Part, headers: bytes, got: dict[str, bytes]) -> bytes:
    """The email as it was sent, without the contents that stayed on the server."""
    head = headers.rstrip(b"\r\n") + b"\r\n\r\n" if headers.strip() else b"\r\n"
    if not part.parts:
        return head + got.get(f"BODY[{part.section}]", b"")
    boundary = _headers(headers).get_boundary()
    if not boundary:
        raise _GiveUpError
    line = b"--" + boundary.encode("ascii", "surrogateescape")
    pieces = [head]
    for inner in part.parts:
        whole = _put_together(inner, got[f"BODY[{inner.section}.MIME]"], got)
        pieces += (line, b"\r\n", whole, b"\r\n")
    return b"".join([*pieces, line, b"--\r\n"])
