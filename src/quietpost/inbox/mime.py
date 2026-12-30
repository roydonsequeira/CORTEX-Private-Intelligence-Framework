"""Parse one email into the fields the inbox stores, within fixed limits.

Every message comes from outside, so this module treats it as hostile: it never
raises on bad input, bounds the work it does, and records what it left out.
The limits are in `Limits`; docs/design/inbox.md gives the reasons for them.
"""

from __future__ import annotations

import re
import secrets
from dataclasses import dataclass, field, replace
from datetime import UTC
from email import policy
from email.header import Header, decode_header, make_header
from email.message import Message
from email.parser import BytesHeaderParser, BytesParser
from email.utils import getaddresses, parsedate_to_datetime
from itertools import islice

from quietpost.inbox.html_text import Mark, cut, move, other_links, read_html, read_links

# A header value longer than this is cut before it is decoded, so one header
# can't make decoding slow. Real headers, References included, stay far below it.
MAX_HEADER_CHARS = 16_384
# Addresses kept per recipient header.
MAX_ADDRESSES = 1_000
# Attachments listed per message.
MAX_ATTACHMENTS = 200
MAX_FILENAME_CHARS = 255

# Mail servers add these above the headers that a message came with.
_FROM_SERVERS = frozenset({"received", "return-path", "delivered-to", "x-received"})

_BOUNDARY_LINE = re.compile(rb"^--\S", re.MULTILINE)
# Where a header block ends. Matching a little late only means reading more of it.
_BLANK_LINE = re.compile(rb"\r?\n\r?\n|\r\r")

# The contents of a part at least this long are cut out before the message is parsed, and
# put back where they are read. The standard library's parser goes line by line, and
# nearly every line of a mailbox belongs to an attachment or to a newsletter's HTML.
MIN_CUT_BYTES = 4 * 1024
_MAX_PART_HEADERS = 16 * 1024
_BASE64 = b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/="
# Stands where contents were cut out. A sender can't guess it.
_CUT = f"cut-{secrets.token_hex(16)}-"


class _CutsDontFitError(Exception):
    """The parser saw the message differently from the search for contents to cut."""


@dataclass(frozen=True)
class Limits:
    """Limits on one message. The defaults are the ones in docs/design/inbox.md."""

    max_message_bytes: int = 50 * 1024 * 1024
    max_depth: int = 20
    max_parts: int = 500
    max_text_bytes: int = 1024 * 1024


@dataclass
class ParsedMessage:
    """The stored fields of one message. Text fields are never None."""

    size: int
    message_id: str = ""
    in_reply_to: str = ""
    references: str = ""
    gm_thread_id: str = ""
    gm_labels: list[str] = field(default_factory=list)
    date: str | None = None
    date_raw: str = ""
    from_name: str = ""
    from_addr: str = ""
    to_addrs: list[str] = field(default_factory=list)
    cc_addrs: list[str] = field(default_factory=list)
    # Where the sender wants answers to go. Mail programs use it without showing it.
    reply_to: list[str] = field(default_factory=list)
    subject: str = ""
    list_unsubscribe: str = ""
    list_unsubscribe_post: str = ""
    list_id: str = ""
    precedence: str = ""
    # RFC 3834: "auto-generated" or "auto-replied" on mail no person wrote.
    auto_submitted: str = ""
    auth_results: list[str] = field(default_factory=list)
    attachments: list[tuple[str, int]] = field(default_factory=list)
    text: str = ""
    # "plain", "html", "both", or "" when the message has no readable text part.
    text_source: str = ""
    # Links, images and hidden text in what came from HTML, as ranges of `text`.
    marks: list[Mark] = field(default_factory=list)
    text_truncated: bool = False
    # What was left out or couldn't be read, e.g. "depth", "parts", "charset".
    problems: list[str] = field(default_factory=list)

    def note(self, problem: str) -> None:
        if problem not in self.problems:
            self.problems.append(problem)


def parse_message(raw: bytes, limits: Limits | None = None) -> ParsedMessage:
    """Parse `raw` (one RFC 5322 message). Never raises on malformed input.

    A message over `limits.max_message_bytes` keeps only its size and the
    problem "size": the caller should skip it before reading it at all, and
    this check is the backstop.
    """
    limits = limits or Limits()
    parsed = ParsedMessage(size=len(raw))
    if len(raw) > limits.max_message_bytes:
        parsed.note("size")
        return parsed

    blank = _BLANK_LINE.search(raw)
    try:
        headers = BytesHeaderParser(policy=policy.compat32).parsebytes(
            raw[: blank.end()] if blank else raw
        )
    except Exception:
        parsed.note("headers")
        return parsed
    try:
        _read_headers(headers, parsed)
    except Exception:
        # Each header is read defensively; this is the backstop.
        parsed.note("headers")

    if not _has_parts(headers):
        # One part: what follows the headers is its contents, so there is nothing to parse.
        try:
            if blank and headers.get_payload():
                # The headers ended early, at a line that isn't one.
                headers = BytesHeaderParser(policy=policy.compat32).parsebytes(raw)
            elif blank:
                headers.set_payload(_as_payload(raw[blank.end() :]))
            _read_body(headers, parsed, limits, {})
        except Exception:
            parsed.note("body")
        return parsed

    # Count boundary-like lines before building the tree: 50 MB of tiny parts would
    # otherwise become hundreds of thousands of objects.
    if _boundary_lines_reach(raw, 4 * limits.max_parts):
        parsed.note("parts")
        return parsed
    quick = _read_with_cuts(raw, parsed, limits)
    if quick:
        return quick
    try:
        message = BytesParser(policy=policy.compat32).parsebytes(raw)
    except RecursionError:
        parsed.note("depth")
        return parsed
    except Exception:
        parsed.note("body")
        return parsed
    try:
        _read_body(message, parsed, limits, {})
    except Exception:
        parsed.note("body")
    return parsed


def _read_with_cuts(raw: bytes, parsed: ParsedMessage, limits: Limits) -> ParsedMessage | None:
    """The message read from a shorter copy of it, or None when it has to be read whole.

    The copy counts only if every cut turned out to be the whole contents of one part.
    """
    try:
        shorter, cuts = _cut_contents(raw)
        if not cuts:
            return None
        attempt = replace(parsed, attachments=[], problems=list(parsed.problems))
        _read_body(BytesParser(policy=policy.compat32).parsebytes(shorter), attempt, limits, cuts)
    except Exception:
        return None
    return None if cuts else attempt


def _as_payload(contents: bytes) -> str:
    """Contents as the standard library's parser keeps them."""
    return contents.decode("ascii", errors="surrogateescape")


def _cut_contents(raw: bytes) -> tuple[bytes, dict[str, bytes]]:
    """`raw` with the contents of its long parts replaced by markers, and what stood
    behind each marker."""
    pieces: list[bytes] = []
    cuts: dict[str, bytes] = {}
    kept = 0
    line = raw.find(b"\n--")
    while line != -1:
        following = raw.find(b"\n--", line + 1)
        end = len(raw) if following == -1 else following
        if end - line >= MIN_CUT_BYTES:
            first = raw.find(b"\n", line + 1, line + _MAX_PART_HEADERS)
            blank = (
                None if first == -1 else _BLANK_LINE.search(raw, first, line + _MAX_PART_HEADERS)
            )
            # The line end before a boundary belongs to the boundary. The parser also takes
            # the last one off an email that breaks off before its closing boundary, so that
            # one stays where it is.
            if following == -1 and raw.endswith(b"\n"):
                end -= 1
            stop = end - 1 if raw[end - 1 : end] == b"\r" else end
            if blank and blank.end() < stop and _can_cut(raw, first + 1, blank.end(), stop):
                marker = f"{_CUT}{len(cuts)}"
                cuts[marker] = raw[blank.end() : stop]
                pieces += (raw[kept : blank.end()], marker.encode("ascii"))
                kept = stop
        line = following
    pieces.append(raw[kept:])
    return b"".join(pieces) if cuts else raw, cuts


def _can_cut(raw: bytes, headers: int, contents: int, end: int) -> bool:
    """Whether the parser would take what lies from `contents` to `end` as it is."""
    # A lone CR also ends a line, so a boundary could follow one. The contents of a
    # multipart or a message part are parsed further.
    if raw.find(b"\r--", contents, end) != -1:
        return False
    part = BytesHeaderParser(policy=policy.compat32).parsebytes(raw[headers:contents])
    return not _has_parts(part)


def _base64_size(contents: bytes) -> int | None:
    """The decoded size of well-formed base64, or None when it is anything else."""
    compact = contents.translate(None, b"\r\n")
    digits = compact.rstrip(b"=")
    padding = len(compact) - len(digits)
    if len(compact) % 4 or padding > 2 or b"=" in digits or digits.translate(None, _BASE64):
        return None
    return len(compact) // 4 * 3 - padding


def _has_parts(headers: Message) -> bool:
    try:
        return headers.get_content_maintype() in ("multipart", "message")
    except Exception:
        return True


def _boundary_lines_reach(raw: bytes, stop: int) -> bool:
    """Whether at least `stop` lines look like MIME boundaries."""
    # A plain count that is never too low, about ten times as fast as the pattern.
    if raw.count(b"\n--") + 1 < stop:
        return False
    return sum(1 for _ in islice(_BOUNDARY_LINE.finditer(raw), stop)) >= stop


# --- Headers -------------------------------------------------------------------


def _header(message: Message, name: str, parsed: ParsedMessage) -> str:
    """The decoded value of the first `name` header, or ""."""
    values = message.get_all(name) or []
    return _decode(values[0], parsed) if values else ""


def _google_header(message: Message, name: str, parsed: ParsedMessage) -> str:
    """A header that Google Takeout adds, or "" when the sender could have written it.

    Takeout puts its headers above everything. What a sender wrote stands below the lines
    that mail servers added on the way, and in a file from another program it would
    otherwise count: "X-Gmail-Labels: Sent" on a stranger's email made it the owner's.
    """
    for key in message:
        if key.lower() == name.lower():
            return _header(message, name, parsed)
        if key.lower() in _FROM_SERVERS:
            break
    return ""


def _decode(value: object, parsed: ParsedMessage) -> str:
    text = _header_text(value)[:MAX_HEADER_CHARS]
    if "=?" in text:
        # RFC 2047 encoded words.
        try:
            text = str(make_header(decode_header(text)))
        except Exception:
            parsed.note("header-encoding")
    # Folded headers keep their line breaks; a stored value is one line.
    return " ".join(text.split())


def _header_text(value: object) -> str:
    """A header's value as text, with raw 8-bit bytes read as UTF-8.

    Under compat32, a header that holds raw 8-bit bytes comes back as a `Header`
    object, and str() of it turns each such byte into U+FFFD. RFC 6532 allows raw
    UTF-8 in headers, so the bytes are read as UTF-8, or as Windows-1252 when
    they aren't valid UTF-8.
    """
    if not isinstance(value, Header):
        return str(value)
    out: list[str] = []
    try:
        for chunk, charset in decode_header(value):
            if isinstance(chunk, str):
                out.append(chunk)
            elif charset in (None, "unknown-8bit", "us-ascii"):
                out.append(_decode_8bit(chunk))
            else:
                try:
                    out.append(chunk.decode(charset, errors="replace"))
                except LookupError:
                    out.append(_decode_8bit(chunk))
    except Exception:
        return str(value)
    return "".join(out)


def _decode_8bit(raw: bytes) -> str:
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("cp1252", errors="replace")


def _addresses(message: Message, name: str, parsed: ParsedMessage) -> list[tuple[str, str]]:
    # The list is split into addresses before any display name is decoded. A
    # name decoded first could hold "<", "," or "@" and change which address
    # the header names: =?UTF-8?B?...?= hiding "Bank <billing@bank.example>,"
    # in front of <attacker@evil.example> would store billing@bank.example.
    values = [_header_text(v)[:MAX_HEADER_CHARS] for v in (message.get_all(name) or [])]
    try:
        pairs = getaddresses(values)
    except Exception:
        parsed.note("addresses")
        return []
    found = [(_decode(n, parsed), a.lower()) for n, a in pairs if a and "@" in a]
    if len(found) > MAX_ADDRESSES:
        parsed.note("addresses")
    return found[:MAX_ADDRESSES]


def _read_headers(message: Message, parsed: ParsedMessage) -> None:
    parsed.message_id = _header(message, "Message-ID", parsed)
    parsed.in_reply_to = _header(message, "In-Reply-To", parsed)
    parsed.references = _header(message, "References", parsed)
    # Google Takeout adds the Gmail thread and labels to every message.
    parsed.gm_thread_id = _google_header(message, "X-GM-THRID", parsed)
    labels = _google_header(message, "X-Gmail-Labels", parsed)
    parsed.gm_labels = [label.strip() for label in labels.split(",") if label.strip()]
    parsed.subject = _header(message, "Subject", parsed)
    parsed.list_unsubscribe = _header(message, "List-Unsubscribe", parsed)
    parsed.list_unsubscribe_post = _header(message, "List-Unsubscribe-Post", parsed)
    parsed.list_id = _header(message, "List-Id", parsed)
    parsed.precedence = _header(message, "Precedence", parsed)
    parsed.auto_submitted = _header(message, "Auto-Submitted", parsed)
    parsed.auth_results = [
        _decode(v, parsed) for v in (message.get_all("Authentication-Results") or [])
    ][:20]

    parsed.date_raw = _header(message, "Date", parsed)
    if parsed.date_raw:
        try:
            when = parsedate_to_datetime(parsed.date_raw)
            if when.tzinfo is None:
                when = when.replace(tzinfo=UTC)
            parsed.date = when.astimezone(UTC).isoformat()
        except Exception:
            parsed.note("date")

    senders = _addresses(message, "From", parsed)
    if senders:
        parsed.from_name, parsed.from_addr = senders[0]
    parsed.to_addrs = [a for _, a in _addresses(message, "To", parsed)]
    parsed.cc_addrs = [a for _, a in _addresses(message, "Cc", parsed)]
    parsed.reply_to = [a for _, a in _addresses(message, "Reply-To", parsed)]


# --- Body ----------------------------------------------------------------------


@dataclass
class _Text:
    """The text of one part, or of several that belong together."""

    text: str = ""
    marks: list[Mark] = field(default_factory=list)
    sources: frozenset[str] = frozenset()

    def __bool__(self) -> bool:
        return bool(self.text or self.marks)

    @property
    def is_plain(self) -> bool:
        return bool(self.text) and self.sources == {"plain"}


def _joined(texts: list[_Text]) -> _Text:
    """Texts shown one after the other."""
    found = [text for text in texts if text]
    if len(found) < 2:
        return found[0] if found else _Text()
    marks: list[Mark] = []
    length = 0
    for text in found:
        marks += move(text.marks, length)
        length += len(text.text) + 2
    return _Text(
        "\n\n".join(text.text for text in found),
        marks,
        frozenset().union(*(text.sources for text in found)),
    )


def _preferred(versions: list[_Text]) -> _Text:
    """The version of a multipart/alternative to keep: the first plain one with text in
    it, or else the last one, which is the sender's best. With it go the links of the
    others: a mail program shows one of those."""
    found = [version for version in versions if version]
    if not found:
        return _Text()
    kept = next((v for v in found if v.is_plain), found[-1])
    links = other_links([m for v in found if v is not kept for m in v.marks], kept.text)
    return replace(kept, marks=kept.marks + links)


class _BodyReader:
    """Reads the text and the attachments of one message.

    A mail program shows every text part of a message, one after the other, and one
    version of a part that comes in several. So does this.
    """

    def __init__(self, parsed: ParsedMessage, limits: Limits, cuts: dict[str, bytes]) -> None:
        self.parsed = parsed
        self.limits = limits
        self.cuts = cuts
        self.had_cuts = bool(cuts)
        self.parts = 0
        # Bytes of text still to be decoded. Markup counts, so it is more than is kept.
        self.budget = 2 * limits.max_text_bytes

    def read(self, part: Message, depth: int = 0, wanted: bool = True) -> _Text:
        """The text of a part, with its attachments listed on the way. When the text isn't
        `wanted`, only its links and the attachments."""
        self.parts += 1
        if self.parts > self.limits.max_parts:
            self.parsed.note("parts")
            return _Text()
        content_type = part.get_content_type()
        if self.had_cuts and part.get_content_maintype() == "message":
            raise _CutsDontFitError
        if content_type == "message/rfc822":
            # A forwarded email is listed as an attachment; its text isn't read.
            _add_attachment(part, self.parsed, name_fallback="message.eml")
            return _Text()
        if part.is_multipart():
            if depth >= self.limits.max_depth:
                self.parsed.note("depth")
                return _Text()
            children = part.get_payload()
            if not isinstance(children, list):
                return _Text()
            versions = content_type == "multipart/alternative"
            texts: list[_Text] = []
            for child in children:
                if self.parts > self.limits.max_parts:
                    break
                if isinstance(child, Message):
                    texts.append(self.read(child, depth + 1, wanted))
                    if versions and texts[-1].is_plain:
                        wanted = False
            return _preferred(texts) if versions else _joined(texts)
        contents = _put_back(part, self.cuts) if self.had_cuts else None
        if _is_attachment(part):
            _add_attachment(part, self.parsed, contents=contents)
            return _Text()
        if not wanted:
            if content_type != "text/html":
                return _Text()
            return _Text(marks=read_links(self._decode(part)), sources=frozenset({"html"}))
        if content_type == "text/plain":
            text = _tidy(self._decode(part))
            return _Text(text, sources=frozenset({"plain"}))
        if content_type == "text/html":
            text, marks = read_html(self._decode(part))
            return _Text(text, marks, frozenset({"html"}))
        return _Text()

    def _decode(self, part: Message) -> str:
        if self.budget <= 0:
            self.parsed.text_truncated = True
            return ""
        text, size = _part_text(part, self.parsed, self.budget)
        self.budget -= size
        return text


def _read_body(
    message: Message, parsed: ParsedMessage, limits: Limits, cuts: dict[str, bytes]
) -> None:
    """Read the text and the attachments. Takes each cut out of `cuts` as it is put back."""
    found = _BodyReader(parsed, limits, cuts).read(message)
    text, marks = found.text, found.marks
    encoded = text.encode("utf-8")
    if len(encoded) > limits.max_text_bytes:
        text = encoded[: limits.max_text_bytes].decode("utf-8", errors="ignore").rstrip()
        marks = cut(marks, len(text))
        parsed.text_truncated = True
    parsed.text = text
    parsed.marks = marks
    if found:
        parsed.text_source = "both" if len(found.sources) > 1 else min(found.sources)


def is_listed_as_attachment(part: Message) -> bool:
    """Whether the reader lists a part, which has no parts of its own, as an attachment."""
    return part.get_content_type() == "message/rfc822" or _is_attachment(part)


def _is_attachment(part: Message) -> bool:
    # str(): with compat32, a header holding raw non-ASCII bytes is a Header object.
    disposition = str(part.get("Content-Disposition") or "").split(";")[0].strip().lower()
    if disposition == "attachment":
        return True
    try:
        has_name = bool(part.get_filename())
    except Exception:
        has_name = False
    return has_name or part.get_content_maintype() not in ("text",)


def _put_back(part: Message, cuts: dict[str, bytes]) -> bytes | None:
    """Give a part its contents back if they were cut out, and return them."""
    marker = part.get_payload()
    if not isinstance(marker, str) or _CUT not in marker:
        return None
    if marker not in cuts:
        # There is more in the part than the marker.
        raise _CutsDontFitError
    contents = cuts.pop(marker)
    part.set_payload(_as_payload(contents))
    return contents


def _add_attachment(
    part: Message, parsed: ParsedMessage, contents: bytes | None = None, name_fallback: str = ""
) -> None:
    if len(parsed.attachments) >= MAX_ATTACHMENTS:
        parsed.note("attachments")
        return
    name = _filename(part, parsed) or name_fallback
    size = None
    if contents and str(part.get("Content-Transfer-Encoding", "")).lower() == "base64":
        # Counting is much quicker than decoding.
        size = _base64_size(contents)
    parsed.attachments.append((name, _attachment_size(part) if size is None else size))


def _filename(part: Message, parsed: ParsedMessage) -> str:
    """An attachment's file name, with raw 8-bit bytes read as in `_header_text`."""
    # The headers go into an empty message as text, so the standard library
    # parses the parameters, RFC 2231 names included, from the right characters.
    holder = Message()
    for header in ("Content-Disposition", "Content-Type"):
        values = part.get_all(header)
        if values:
            holder[header] = _header_text(values[0])[:MAX_HEADER_CHARS]
    try:
        name = holder.get_filename() or ""
    except Exception:
        parsed.note("filename")
        return ""
    return _decode(name, parsed)[:MAX_FILENAME_CHARS] if name else ""


def _attachment_size(part: Message) -> int:
    """An attachment's size once decoded; an attached email's size as written out."""
    try:
        payload = part.get_payload(decode=True)
        if isinstance(payload, bytes):
            return len(payload)
        # A message/rfc822 part holds the attached email already parsed.
        inner = part.get_payload()
        if isinstance(inner, list):
            return sum(len(m.as_bytes()) for m in inner if isinstance(m, Message))
    except Exception:
        pass
    return 0


def _part_text(part: Message, parsed: ParsedMessage, max_bytes: int) -> tuple[str, int]:
    """A part's text, and how many bytes of it were read."""
    try:
        payload = part.get_payload(decode=True)
    except Exception:
        parsed.note("transfer-encoding")
        return "", 0
    if not isinstance(payload, bytes):
        return "", 0
    if len(payload) > max_bytes:
        payload = payload[:max_bytes]
        parsed.text_truncated = True
    charset = "utf-8"
    try:
        charset = part.get_content_charset() or "utf-8"
        return payload.decode(charset, errors="replace"), len(payload)
    except (LookupError, ValueError):
        parsed.note("charset")
        return payload.decode("utf-8", errors="replace"), len(payload)


def _tidy(text: str) -> str:
    """Normalise line ends, drop NULs, strip trailing spaces, keep one blank line."""
    lines = [line.rstrip() for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n")]
    out: list[str] = []
    for line in lines:
        line = line.replace("\x00", "")
        if not line and (not out or not out[-1]):
            continue
        out.append(line)
    return "\n".join(out).strip()
