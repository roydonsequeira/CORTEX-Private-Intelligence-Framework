"""A stored email as the blocks a page shows it in.

The page draws them as they are: which words are a link, where the link really goes,
which text was hidden and which image wasn't loaded are decided here, where it is tested.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass, field
from itertools import pairwise
from typing import Literal

from quietpost.inbox.html_text import Mark

# Characters that leave no ink. Mail pads a hidden preview line with rows of them.
_BLANK = (
    "[\\s\N{SOFT HYPHEN}\N{COMBINING GRAPHEME JOINER}\N{ZERO WIDTH SPACE}"
    "\N{ZERO WIDTH NON-JOINER}\N{ZERO WIDTH JOINER}\N{WORD JOINER}\N{ZERO WIDTH NO-BREAK SPACE}]"
)
_NO_INK = re.compile(_BLANK + "*")
_PADDING = re.compile(_BLANK + "{6,}")


@dataclass(frozen=True)
class Link:
    """Where some words, or an image, link to."""

    address: str
    host: str  # "" for an address that names no site, such as a phone number
    claims: str  # the site its text names, when it goes to another one


@dataclass(frozen=True)
class Piece:
    """Some words of the email, all of one link or of none."""

    text: str
    link: Link | None = None


@dataclass
class Block:
    """A paragraph, a hidden paragraph, or an image that wasn't loaded."""

    kind: Literal["text", "hidden", "image"]
    pieces: list[Piece] = field(default_factory=list)
    # For an image: its name or its description, its site, and what it links to.
    name: str = ""
    host: str = ""
    links: list[Link] = field(default_factory=list)


def _link(mark: Mark) -> Link:
    return Link(mark.value, mark.host, mark.claims)


def letter_blocks(text: str, marks: list[Mark]) -> list[Block]:
    """The email's text in order, cut where a paragraph ends, a link starts or ends, or
    hidden text does."""
    blocks: list[Block] = []
    points = [m for m in marks if m.kind == "image" or (m.kind == "link" and m.start == m.end)]
    spans = [m for m in marks if m.kind in ("link", "hidden") and m.start < m.end]
    links = [m for m in spans if m.kind == "link"]
    hidden = [m for m in spans if m.kind == "hidden"]
    edges = sorted(
        {0, len(text), *(p.start for p in points)} | {e for m in spans for e in (m.start, m.end)}
    )
    at_link = at_hidden = at_point = 0

    def place(position: int) -> None:
        nonlocal at_point
        while at_point < len(points) and points[at_point].start <= position:
            point = points[at_point]
            at_point += 1
            if point.kind == "image":
                blocks.append(Block("image", name=point.value, host=point.host))
            elif blocks and blocks[-1].kind == "image":
                # The link was around the images just before it.
                blocks[-1].links.append(_link(point))
            else:
                blocks.append(Block("image", links=[_link(point)]))

    for start, end in pairwise(edges):
        place(start)
        while at_link < len(links) and links[at_link].end <= start:
            at_link += 1
        while at_hidden < len(hidden) and hidden[at_hidden].end <= start:
            at_hidden += 1
        link = links[at_link] if at_link < len(links) and links[at_link].start <= start else None
        is_hidden = at_hidden < len(hidden) and hidden[at_hidden].start <= start
        kind: Literal["text", "hidden"] = "hidden" if is_hidden else "text"
        for index, words in enumerate(text[start:end].split("\n\n")):
            if index or not blocks or blocks[-1].kind != kind:
                blocks.append(Block(kind))
            if is_hidden:
                words = _PADDING.sub(" ", words)
            if words:
                blocks[-1].pieces.append(Piece(words, _link(link) if link else None))
    place(len(text))
    return list(_with_ink(blocks))


def _with_ink(blocks: list[Block]) -> Iterator[Block]:
    """The blocks that show something."""
    for block in blocks:
        if block.kind == "image" or not _NO_INK.fullmatch("".join(p.text for p in block.pieces)):
            yield block
