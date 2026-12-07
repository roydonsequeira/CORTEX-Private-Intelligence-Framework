"""Parse one email into the fields the inbox stores, within fixed limits.

Every message comes from outside, so this module treats it as hostile: it never
raises on bad input, bounds the work it does, and records what it left out.
The limits are in `Limits`; docs/design/inbox.md gives the reasons for them.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import UTC
from email import policy
from email.header import Header, decode_header, make_header
from email.message import Message
from email.parser import BytesHeaderParser, BytesParser
from email.utils import getaddresses, parsedate_to_datetime
from html.parser import HTMLParser

# A header value longer than this is cut before it is decoded, so one header
# can't make decoding slow. Real headers, References included, stay far below it.
MAX_HEADER_CHARS = 16_384
# Addresses kept per recipient header.
MAX_ADDRESSES = 1_000
# Attachments listed per message.
MAX_ATTACHMENTS = 200
MAX_FILENAME_CHARS = 255

_BOUNDARY_LINE = re.compile(rb"^--\S", re.MULTILINE)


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
    # "plain", "html" or "" when the message has no readable text part.
    text_source: str = ""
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

    try:
        headers = BytesHeaderParser(policy=policy.compat32).parsebytes(raw)
    except Exception:
        parsed.note("headers")
        return parsed
    try:
        _read_headers(headers, parsed)
    except Exception:
        # Each header is read defensively; this is the backstop.
        parsed.note("headers")

    # Count boundary-like lines before building the tree of a message with
    # parts: 50 MB of tiny parts would otherwise become hundreds of thousands of
    # objects. A message of one part is never split, whatever its lines hold.
    if (
        _has_parts(headers)
        and _count_up_to(_BOUNDARY_LINE, raw, 4 * limits.max_parts) >= 4 * limits.max_parts
    ):
        parsed.note("parts")
        return parsed
    try:
        message = BytesParser(policy=policy.compat32).parsebytes(raw)
    except RecursionError:
        parsed.note("depth")
        return parsed
    except Exception:
        parsed.note("body")
        return parsed
    try:
        _read_body(message, parsed, limits)
    except Exception:
        parsed.note("body")
    return parsed


def _has_parts(headers: Message) -> bool:
    try:
        return headers.get_content_maintype() in ("multipart", "message")
    except Exception:
        return True


def _count_up_to(pattern: re.Pattern[bytes], data: bytes, stop: int) -> int:
    count = 0
    for _ in pattern.finditer(data):
        count += 1
        if count >= stop:
            break
    return count


# --- Headers -------------------------------------------------------------------


def _header(message: Message, name: str, parsed: ParsedMessage) -> str:
    """The decoded value of the first `name` header, or ""."""
    values = message.get_all(name) or []
    return _decode(values[0], parsed) if values else ""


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
    parsed.gm_thread_id = _header(message, "X-GM-THRID", parsed)
    labels = _header(message, "X-Gmail-Labels", parsed)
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


# --- Body ----------------------------------------------------------------------


def _read_body(message: Message, parsed: ParsedMessage, limits: Limits) -> None:
    plain: str | None = None
    html: str | None = None
    parts = 0
    stack: list[tuple[Message, int]] = [(message, 0)]
    while stack:
        part, depth = stack.pop()
        parts += 1
        if parts > limits.max_parts:
            parsed.note("parts")
            break
        content_type = part.get_content_type()
        if content_type == "message/rfc822":
            # A forwarded email is listed as an attachment; its text isn't read.
            _add_attachment(part, parsed, name_fallback="message.eml")
            continue
        if part.is_multipart():
            if depth >= limits.max_depth:
                parsed.note("depth")
                continue
            children = part.get_payload()
            if isinstance(children, list):
                # Reversed, so the stack pops them in document order.
                stack.extend(
                    (child, depth + 1) for child in reversed(children) if isinstance(child, Message)
                )
            continue
        if _is_attachment(part):
            _add_attachment(part, parsed)
            continue
        if content_type == "text/plain" and plain is None:
            plain = _part_text(part, parsed, 2 * limits.max_text_bytes)
        elif content_type == "text/html" and html is None:
            html = _part_text(part, parsed, 2 * limits.max_text_bytes)

    text, source = "", ""
    if plain is not None and plain.strip():
        text, source = plain, "plain"
    elif html is not None:
        text, source = html_to_text(html), "html"
    text = _tidy(text)
    encoded = text.encode("utf-8")
    if len(encoded) > limits.max_text_bytes:
        text = encoded[: limits.max_text_bytes].decode("utf-8", errors="ignore").rstrip()
        parsed.text_truncated = True
    parsed.text = text
    parsed.text_source = source if text else ""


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


def _add_attachment(part: Message, parsed: ParsedMessage, name_fallback: str = "") -> None:
    if len(parsed.attachments) >= MAX_ATTACHMENTS:
        parsed.note("attachments")
        return
    name = _filename(part, parsed) or name_fallback
    parsed.attachments.append((name, _attachment_size(part)))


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


def _part_text(part: Message, parsed: ParsedMessage, max_bytes: int) -> str:
    try:
        payload = part.get_payload(decode=True)
    except Exception:
        parsed.note("transfer-encoding")
        return ""
    if not isinstance(payload, bytes):
        return ""
    if len(payload) > max_bytes:
        payload = payload[:max_bytes]
        parsed.text_truncated = True
    charset = "utf-8"
    try:
        charset = part.get_content_charset() or "utf-8"
        return payload.decode(charset, errors="replace")
    except (LookupError, ValueError):
        parsed.note("charset")
        return payload.decode("utf-8", errors="replace")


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


# --- HTML ----------------------------------------------------------------------

_SKIP = {"script", "style", "head", "title", "template", "noscript", "svg"}
_BLOCK = {
    "address",
    "article",
    "blockquote",
    "br",
    "dd",
    "div",
    "dl",
    "dt",
    "footer",
    "h1",
    "h2",
    "h3",
    "h4",
    "h5",
    "h6",
    "header",
    "hr",
    "li",
    "ol",
    "p",
    "pre",
    "section",
    "table",
    "td",
    "th",
    "tr",
    "ul",
}


class _TextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.chunks: list[str] = []
        self.skip_depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in _SKIP:
            self.skip_depth += 1
        elif tag in _BLOCK:
            self.chunks.append("\n")

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in _BLOCK:
            self.chunks.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in _SKIP:
            self.skip_depth = max(0, self.skip_depth - 1)
        elif tag in _BLOCK:
            self.chunks.append("\n")

    def handle_data(self, data: str) -> None:
        if not self.skip_depth:
            self.chunks.append(data)


def html_to_text(html: str) -> str:
    """The text of an HTML document: no markup, scripts, styles or head.

    Hidden text (for example under `display:none`) is kept on purpose: it is
    part of what the sender wrote, and later checks look for text aimed at an AI.
    """
    extractor = _TextExtractor()
    try:
        extractor.feed(html)
        extractor.close()
    except Exception:
        pass
    joined = "".join(extractor.chunks)
    # Collapse runs of spaces within lines; _tidy handles blank lines.
    return "\n".join(" ".join(line.split()) for line in joined.split("\n"))
