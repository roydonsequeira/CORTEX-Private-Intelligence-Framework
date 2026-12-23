"""The text of an HTML email, and where its links, images and hidden parts were.

The HTML itself is never stored or shown. What a reader of the text would miss is kept
as marks beside it: the address a link really goes to, an image that wasn't loaded, and
text the email hides from its reader. Each mark is a range of the text.

An email's HTML is hostile input, so this reads it in one pass, in time that grows with
its length, and never raises on it. The standard library's `HTMLParser` doesn't promise
that: on Python 3.13.1, 20 KB of "<a <a <a" took it 19 seconds. It also reads
some malformed tags differently from a browser, and differently from one Python release
to the next, which would let an email show its reader words that Quietpost doesn't see.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass, replace
from functools import lru_cache
from html import unescape
from typing import Literal
from unicodedata import normalize
from urllib.parse import unquote

from quietpost.domains import registrable_domain, suffix_rules

# Marks kept per message, and characters kept of an address and of an image's name.
MAX_MARKS = 1_000
MAX_ADDRESS_CHARS = 300
MAX_NAME_CHARS = 100
# Sites listed for the version of an email that isn't kept.
MAX_OTHER_SITES = 20

# Elements in which nothing is a tag: they last until their own end tag. A mail program
# shows what _SHOWN_RAW hold, and nothing of the others. The head isn't one of them:
# text that stands in it by mistake is shown, and one that is never closed ends anyway.
_SHOWN_RAW = frozenset({"textarea", "xmp"})
_RAW = {
    name: re.compile(rf"</{name}(?=[\t\n\f\r />])", re.IGNORECASE)
    for name in ("script", "style", "title", "iframe", "noembed", "noframes", *_SHOWN_RAW)
}
_BLOCK = frozenset(
    {
        "address", "article", "blockquote", "br", "dd", "div", "dl", "dt", "footer", "h1", "h2",
        "h3", "h4", "h5", "h6", "header", "hr", "li", "ol", "p", "pre", "section", "table", "td",
        "th", "tr", "ul",
    }
)  # fmt: skip
_VOID = frozenset(
    {
        "area", "base", "br", "col", "embed", "hr", "image", "img", "input", "link", "meta",
        "source", "wbr",
    }
)  # fmt: skip
_HIDING_STYLE = re.compile(
    r"\bdisplay\s*:\s*none|\bvisibility\s*:\s*hidden"
    r"|(?<![-\w])opacity\s*:\s*(?:0(?:\.0*)?|\.0+)(?![.\d])",
    re.IGNORECASE,
)
_NO_HEIGHT = re.compile(r"\bmax-height\s*:\s*0(?![.\d])", re.IGNORECASE)
_CLIPPED = re.compile(r"\boverflow\s*:\s*hidden", re.IGNORECASE)
_KEEPS_LINES = re.compile(r"\bwhite-space\s*:\s*(?:pre|break-spaces)", re.IGNORECASE)

# What a browser drops from an address before it reads it.
_DROPPED = re.compile(r"[\t\r\n]+")
_EDGES = "".join(map(chr, range(0x21)))
_SCHEME = re.compile(r"([a-z][a-z0-9+.-]*):", re.IGNORECASE)
# A link's text that names a site: with "https://" or "www." anywhere in it, or, when it
# is all there is, as a bare domain or an email address.
_SHOWN_ADDRESS = re.compile(r"(?:https?://|www\.)[^\s<>\"']+", re.IGNORECASE)
_SHOWN_DOMAIN = re.compile(
    r"(?:[\w.+-]{1,64}@)?((?:[\w-]{1,63}\.){1,8}([a-z]{2,24}))(?:/\S*)?", re.I
)


@dataclass(frozen=True)
class Mark:
    """A range of a message's text, or a point in it when start and end are equal."""

    # "other-link": a link only in the version of the email that isn't kept, at its end.
    kind: Literal["link", "image", "hidden", "other-link"]
    start: int
    end: int
    # A link's address or an image's name, as the sender wrote it, cut at a limit.
    value: str = ""
    # The site a link or an image is at, worked out from the whole address.
    host: str = ""
    # The site a link's text names, when the link goes to another one.
    claims: str = ""


def _clean(address: str) -> str:
    return _DROPPED.sub("", address).strip(_EDGES)


def address_host(address: str) -> str:
    """The site an address goes to, the way a browser reads it, or "" for none.

    Not `urlsplit`: a browser reads a backslash as a slash, and any number of slashes
    after `https:`, so the two can name different sites for one address.
    """
    address = _clean(address)
    scheme = _SCHEME.match(address)
    if not scheme:
        # "//site/path" takes the scheme of the page. Anything else has no site.
        return _authority_host(address) if address[:2].replace("\\", "/") == "//" else ""
    rest = address[scheme.end() :]
    name = scheme.group(1).lower()
    if name == "mailto":
        first = re.split(r"[?,]", unquote(rest), maxsplit=1)[0]
        return _ascii_host(first.rpartition("@")[2].strip(" <>")) if "@" in first else ""
    if name in ("http", "https", "ftp"):
        return _authority_host(rest)
    return ""


_AUTHORITY = re.compile(r"[/\\]*([^/\\?#]*)")


def _authority_host(rest: str) -> str:
    """The host in what follows "https:"."""
    found = _AUTHORITY.match(rest)
    return _host(found[1].rpartition("@")[2]) if found else ""


@lru_cache(maxsize=4_096)  # a newsletter has a hundred links to a few sites
def _host(host: str) -> str:
    if host.startswith("["):
        return host.partition("]")[0].lower() + "]"  # an IPv6 address
    return _ascii_host(unquote(re.sub(r":\d*$", "", host)))


# Characters a browser drops from a host: soft hyphen, zero-width space, word joiner,
# zero-width no-break space.
_IGNORED = dict.fromkeys((0xAD, 0x200B, 0x2060, 0xFEFF))


def _ascii_host(host: str) -> str:
    """A host in lower case, as DNS holds it, so a look-alike letter shows as xn--.

    Not Python's "idna" codec, which turns \N{LATIN SMALL LETTER SHARP S} into "ss":
    since 2008 the two are different names, and a browser goes to the one that is written.
    """
    if not host.isascii():
        host = normalize("NFKC", host.translate(_IGNORED)).replace("\N{IDEOGRAPHIC FULL STOP}", ".")
    # No name is longer than 253 characters, and the end of one says whose it is.
    labels = host.lower().strip(".")[-253:].split(".")
    return ".".join(
        label if label.isascii() else "xn--" + label.encode("punycode").decode("ascii")
        for label in labels
    )


def claimed_host(text: str, host: str) -> str:
    """The site a link's text names, or "" when it names none, or the one it goes to."""
    if "." not in text:
        return ""
    text = text.strip()
    address = _SHOWN_ADDRESS.search(text)
    if address:
        shown = address[0]
        claimed = address_host(shown if "://" in shown else f"https://{shown}").rstrip(".,;:!)")
    else:
        domain = _SHOWN_DOMAIN.fullmatch(text)
        # "Node.js" isn't a site: its last part has to be a real one, or a test one.
        ending = domain[2].lower() if domain else ""
        if not domain or not (ending in suffix_rules().exact or ending == "example"):
            return ""
        claimed = _ascii_host(domain[1])
    return "" if registrable_domain(claimed) == registrable_domain(host) else claimed


@dataclass
class _Element:
    """An element being followed to its end tag, with the same tags inside it counted."""

    tag: str
    depth: int = 1
    start: int | None = None  # where its first text stands


@dataclass
class _Link(_Element):
    address: str = ""
    has_image: bool = False
    pieces: int = 0  # how many pieces of text came before it


# --- Tags and text ---------------------------------------------------------------

_SPACE = r"\t\n\f\r "
_TAG_NAME = re.compile(rf"[a-z][^{_SPACE}/>]*", re.IGNORECASE)
# The end of the tag, or an attribute: its name, and its value in one of three forms.
_ATTRIBUTE = re.compile(
    rf"[{_SPACE}/]*(?:(>)|(=?[^{_SPACE}/>=]*)"
    rf"(?:[{_SPACE}]*=[{_SPACE}]*(?:\"([^\"]*)\"|'([^']*)'|([^{_SPACE}>\"'][^{_SPACE}>]*)|(?=>)|(\Z|[\"'])))?)"
)
_COMMENT_END = re.compile(r"--!?>")
_CDATA = "<![CDATA["

Attributes = dict[str, str]


@dataclass(frozen=True)
class _Tag:
    name: str
    attributes: Attributes
    is_end: bool = False
    is_empty: bool = False  # written as <name/>


def _tag(html: str, at: int, is_end: bool) -> tuple[_Tag, int] | None:
    """The tag whose name starts at `at`, and where it ends. None when it never does."""
    name = _TAG_NAME.match(html, at)
    assert name is not None
    position = name.end()
    attributes: Attributes = {}
    while position < len(html):
        found = _ATTRIBUTE.match(html, position)
        assert found is not None
        position = found.end()
        if found[1]:
            tag = _Tag(name[0].lower(), attributes, is_end, html[position - 2] == "/")
            return tag, position
        _, attribute, double, single, bare, unfinished = found.groups()
        if unfinished is not None:
            return None  # a quote that never closes
        value = double or single or bare or ""
        # Of two attributes with one name, a browser uses the first.
        attributes.setdefault(attribute.lower(), unescape(value) if "&" in value else value)
    return None


def _tokens(html: str) -> Iterator[str | _Tag]:
    """The text and the tags of a document, split where a browser splits them.

    Where following a browser exactly would take its whole parser, more is given out than
    it shows, never less: an email mustn't hold words that its reader sees and Quietpost
    doesn't. So an element that is never closed doesn't hide the rest of the email, and
    after an <svg> or a <math>, inside which other rules hold, no contents are dropped.
    """
    position = text = 0  # `text` is where the text not given out yet starts
    foreign = False
    unclosed: set[str] = set()  # looked for once and not found, so never again
    while (less := html.find("<", position)) != -1:
        following = html[less + 1 : less + 2]
        is_end = following == "/"
        name = less + 2 if is_end else less + 1
        is_tag = html[name : name + 1].isascii() and html[name : name + 1].isalpha()
        if not is_tag and following not in ("/", "!", "?"):
            position = less + 1  # a "<" that is only a character
            continue
        if less > text:
            yield _characters(html[text:less])
        if foreign and html.startswith(_CDATA, less) and _CDATA not in unclosed:
            end = html.find("]]>", less)
            if end == -1:
                unclosed.add(_CDATA)
                position = text = less + len(_CDATA)
                continue
            yield html[less + len(_CDATA) : end]
            position = text = end + 3
            continue
        if not is_tag:
            end = _after_comment(html, less)
            if end == -1:
                return
            position = text = end
            continue
        read = _tag(html, name, is_end)
        if read is None:
            return  # left open at the end, such as "<a href=": a browser drops it too
        tag, position = read
        text = position
        yield tag
        foreign = foreign or tag.name in ("svg", "math")
        if is_end or tag.name not in _RAW or tag.name in unclosed:
            continue
        closed = _RAW[tag.name].search(html, position)
        if closed is None and tag.name in _SHOWN_RAW:
            break  # all that follows is shown as it is written, tags too
        if closed is None:
            unclosed.add(tag.name)
            continue
        # HTML takes <title/> for an open tag. Its writer didn't.
        if foreign or tag.is_empty or tag.name in _SHOWN_RAW:
            yield _characters(html[position : closed.start()])
        position = text = closed.start()
    if text < len(html):
        yield _characters(html[text:])


def _after_comment(html: str, start: int) -> int:
    """Where a comment, a doctype or a tag with no name ends, or -1."""
    if not html.startswith("<!--", start):
        return html.find(">", start) + 1 or -1
    for empty in ("<!-->", "<!--->"):
        if html.startswith(empty, start):
            return start + len(empty)
    end = _COMMENT_END.search(html, start + 4)
    return end.end() if end else -1


def _characters(text: str) -> str:
    return unescape(text) if "&" in text else text


# --- Reading ---------------------------------------------------------------------


class _Reader:
    def __init__(self) -> None:
        self.pieces: list[str] = []
        self.length = 0
        self.marks: list[Mark] = []
        # Line ends since the last text, and whether a space came after it.
        self._breaks = 0
        self._space = False
        self._hidden: _Element | None = None
        self._lines: _Element | None = None
        self._link: _Link | None = None

    # --- Text ---

    def _write(self, text: str) -> None:
        """Add text to the current line, with each run of spaces as one."""
        words = text.split()
        if not words:
            self._space = self._space or bool(text)
            return
        if not self.pieces:
            gap = ""
        elif self._breaks:
            gap = "\n" if self._breaks == 1 else "\n\n"
        else:
            gap = " " if self._space or text[0].isspace() else ""
        piece = " ".join(words)
        start = self.length + len(gap)
        for element in (self._link, self._hidden):
            if element and element.start is None:
                element.start = start
        self.pieces.append(gap + piece)
        self.length = start + len(piece)
        self._breaks = 0
        self._space = text[-1].isspace()

    def _break(self) -> None:
        self._breaks += 1
        self._space = False

    def text(self, data: str) -> None:
        data = data.replace("\x00", "")
        if not self._lines:
            # A line end in HTML is a space, unless the element keeps them.
            self._write(data)
            return
        for index, line in enumerate(data.split("\n")):
            if index:
                self._break()
            self._write(line)

    # --- Marks ---

    def _mark(self, mark: Mark) -> None:
        if len(self.marks) < MAX_MARKS:
            self.marks.append(mark)

    def _close_link(self) -> None:
        link, self._link = self._link, None
        # A link with no text and no image can't be seen or clicked.
        if link and (link.start is not None or link.has_image):
            self._add_link(link)

    def _add_link(self, link: _Link) -> None:
        start = self.length if link.start is None else link.start
        host = address_host(link.address)
        text = "".join(self.pieces[link.pieces : link.pieces + 20])
        value = link.address[:MAX_ADDRESS_CHARS]
        self._mark(Mark("link", start, self.length, value, host, claimed_host(text[:500], host)))

    def _close_hidden(self) -> None:
        hidden, self._hidden = self._hidden, None
        if hidden and hidden.start is not None:
            self._mark(Mark("hidden", hidden.start, self.length))

    def _add_image(self, attributes: Attributes) -> None:
        source = attributes.get("src", "")
        name = " ".join(attributes.get("alt", "").split())
        if self._link:
            self._link.has_image = True
        if not name and any(_is_tiny(attributes.get(side, "")) for side in ("width", "height")):
            return  # a spacer or a tracking pixel
        host = "" if source[:5].lower() in ("cid:", "data:") else address_host(source)
        if not name and host:
            name = unquote(re.split(r"[?#]", source, maxsplit=1)[0].rpartition("/")[2])
        mark = Mark("image", self.length, self.length, name[:MAX_NAME_CHARS], host)
        if mark not in self.marks[-1:]:
            self._mark(mark)

    # --- Tags ---

    def start(self, tag: str, attributes: Attributes) -> None:
        if tag in _BLOCK:
            # A paragraph can't hold a block, so one ends a paragraph left open.
            for element in (self._hidden, self._lines):
                if element and element.tag == "p" and tag != "br":
                    self._end(element)
            self._break()
        for element in (self._hidden, self._lines):
            if element and element.tag == tag:
                element.depth += 1
        if tag in ("img", "image"):
            self._add_image(attributes)
        elif tag in ("a", "area"):
            if tag == "a":
                self._close_link()
            address = _clean(attributes.get("href", ""))
            if address and not address.startswith("#"):
                link = _Link(tag, address=address, has_image=tag == "area", pieces=len(self.pieces))
                if tag == "a":
                    self._link = link
                else:
                    self._add_link(link)  # a part of an image, with no text of its own
        if tag in _VOID or not attributes and tag != "pre":
            return
        style = attributes.get("style", "")
        if not self._hidden and ("hidden" in attributes or (style and _hides(style))):
            self._hidden = _Element(tag)
        if not self._lines and (tag == "pre" or (style and _KEEPS_LINES.search(style))):
            self._lines = _Element(tag)

    def end(self, tag: str) -> None:
        if tag == "a":
            self._close_link()
        for element in (self._hidden, self._lines):
            if element and element.tag == tag:
                element.depth -= 1
                if not element.depth:
                    self._end(element)
        if tag in _BLOCK:
            self._break()

    def _end(self, element: _Element) -> None:
        if element is self._hidden:
            self._close_hidden()
        else:
            self._lines = None

    def finish(self) -> None:
        self._close_link()
        self._close_hidden()


def _hides(style: str) -> bool:
    return bool(
        _HIDING_STYLE.search(style) or (_NO_HEIGHT.search(style) and _CLIPPED.search(style))
    )


def _is_tiny(size: str) -> bool:
    """Whether an image side of this size is too small to see."""
    return bool(re.fullmatch(r"\s*[0-3](?:px)?\s*", size))


def read_html(html: str) -> tuple[str, list[Mark]]:
    """The text of an HTML document and its marks, in the order they start.

    No markup, scripts, styles or title. Hidden text is kept, and marked: it is part of
    what the sender wrote, and later checks look for text aimed at an AI. Only text
    hidden by its own element's `style` or `hidden` attribute is recognised, not text
    hidden by a style sheet, by its colour or by its size.
    """
    reader = _Reader()
    for token in _tokens(html):
        if isinstance(token, str):
            reader.text(token)
        elif token.is_end:
            reader.end(token.name)
        else:
            reader.start(token.name, token.attributes)
    reader.finish()
    return "".join(reader.pieces), sorted(reader.marks, key=lambda mark: mark.start)


_LINK_START = re.compile(rf"<(?=a[{_SPACE}/])", re.IGNORECASE)
_LINK_END = re.compile(r"</?a\b", re.IGNORECASE)
_DOT = re.compile(r"[.&]")  # or a character reference, which could be one


def read_links(html: str) -> list[Mark]:
    """The links of an HTML document whose text isn't wanted: the first one to each site,
    and the first whose text names another. Much quicker than `read_html`. A link inside
    a comment counts too, because Outlook shows some of those."""
    found: dict[tuple[str, bool], Mark] = {}
    position = 0
    while start := _LINK_START.search(html, position):
        read = _tag(html, start.end(), False)
        if read is None:
            break
        tag, position = read
        host = address_host(tag.attributes.get("href", ""))
        if not host:
            continue
        end = _LINK_END.search(html, position, position + 1_000)
        words = html[position : end.start()] if end else ""
        # Most links are to a site already found, with a text that names none.
        claims = claimed_host(read_html(words)[0][:500], host) if _DOT.search(words) else ""
        if (host, bool(claims)) not in found:
            address = _clean(tag.attributes["href"])[:MAX_ADDRESS_CHARS]
            found[host, bool(claims)] = Mark("link", 0, 0, address, host, claims)
        if len(found) >= 2 * MAX_OTHER_SITES:
            break
    return list(found.values())


def other_links(marks: list[Mark], text: str) -> list[Mark]:
    """What to keep of the links of a version that `text` stands in for: one per site,
    unless the text names the site and the link's own text names no other."""
    named = text.lower()
    kept: dict[str, Mark] = {}
    for mark in marks:
        if mark.kind != "link" or not mark.host:
            continue
        if not mark.claims and registrable_domain(mark.host) in named:
            continue
        if mark.host not in kept or (mark.claims and not kept[mark.host].claims):
            kept[mark.host] = replace(mark, kind="other-link", start=len(text), end=len(text))
    return list(kept.values())[:MAX_OTHER_SITES]


def move(marks: list[Mark], by: int) -> list[Mark]:
    """The marks of a text that now starts `by` characters further on."""
    return [replace(m, start=m.start + by, end=m.end + by) for m in marks] if by else marks


def cut(marks: list[Mark], length: int) -> list[Mark]:
    """The marks of a text that was cut at `length`."""
    return [replace(m, end=min(m.end, length)) for m in marks if m.start < length]
