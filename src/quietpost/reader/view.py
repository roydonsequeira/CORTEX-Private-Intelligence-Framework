"""What the Reader gets of an email: the words its owner sees, and nothing else.

Text that the email hides from its reader is left out, and so are characters that show
nothing. Whatever hides there was not written for the owner, so it is no source for a
figure, and leaving it out takes away a place for instructions to a model.
"""

from __future__ import annotations

import re
import unicodedata
from bisect import bisect_right
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any, Literal

from quietpost.inbox.html_text import Mark

Part = Literal["sender", "address", "subject", "text"]

# What one email may take of the model's context, in tokens as _cost estimates them.
MAX_TOKENS = 4_000
_LONGEST_WORD = 200

_ADDRESS = re.compile(r"(https?://[^\s/?#<>\"']{1,253})[^\s<>\"']*", re.IGNORECASE)
# An override shows the characters after it in the opposite order, so ₹994 can look like
# ₹499. Honest mail has no use for it.
_OVERRIDE = re.compile(
    "[\N{LEFT-TO-RIGHT OVERRIDE}\N{RIGHT-TO-LEFT OVERRIDE}][^\N{POP DIRECTIONAL FORMATTING}\n]*"
)
_NOTHING_TO_SEE = {"Cc", "Cf", "Co", "Cs", "Cn"}


@dataclass(frozen=True)
class Quote:
    """A piece of an email: which part it is in, from where to where, and its words."""

    part: Part
    start: int
    end: int
    text: str


@dataclass(frozen=True)
class Shown:
    """One part of an email as its reader sees it."""

    part: Part
    text: str
    # Where each character of `text` stands in the stored part.
    at: list[int] = field(repr=False)
    # Whether the end of the part was left out because it is too long.
    cut: bool = False

    def quote(self, start: int, end: int) -> Quote:
        return Quote(self.part, self.at[start], self.at[end - 1] + 1, self.text[start:end])

    def line(self, start: int, end: int, around: int) -> tuple[str, str]:
        """What stands before and after a range on its line, up to `around` characters."""
        first = max(self.text.rfind("\n", 0, start) + 1, start - around)
        stop = self.text.find("\n", end)
        last = min(len(self.text) if stop < 0 else stop, end + around)
        return self.text[first:start], self.text[end:last]


@dataclass(frozen=True)
class Email:
    """An email as the Reader reads it."""

    sender: Shown
    address: Shown
    subject: Shown
    text: Shown
    sent: date | None

    @property
    def parts(self) -> tuple[Shown, Shown, Shown, Shown]:
        return self.sender, self.subject, self.text, self.address

    @property
    def cut(self) -> bool:
        return any(part.cut for part in self.parts)


def _cost(char: str) -> float:
    """About how many tokens a character takes, on the high side for most mail.

    Counted with qwen2.5: 0.2 for English, 1 for each digit, 0.9 for Hindi, 1.5 for Telugu.
    """
    if not char.isascii():
        return 1.5
    if char == "\n":
        # With the "| " that every line gets.
        return 2.0
    return 1.0 if char.isdigit() else 0.34


def tokens(text: str) -> float:
    """About how many tokens a text takes in a model's context."""
    return sum(map(_cost, text))


def _hidden(text: str, marks: list[Mark]) -> list[tuple[int, int]]:
    ranges = [(m.start, m.end) for m in marks if m.kind == "hidden" and m.start < m.end]
    ranges += [match.span() for match in _OVERRIDE.finditer(text)]
    # The rest of a long address says nothing to a reader, and holds numbers that aren't sums.
    ranges += [(match.end(1), match.end()) for match in _ADDRESS.finditer(text)]
    return _merged(ranges)


def _merged(ranges: list[tuple[int, int]]) -> list[tuple[int, int]]:
    merged: list[tuple[int, int]] = []
    for start, end in sorted(ranges):
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(end, merged[-1][1]))
        elif start < end:
            merged.append((start, end))
    return merged


def _seen(text: str, marks: list[Mark]) -> Iterator[tuple[int, str]]:
    """The characters that show something, each with its position."""
    hidden = _hidden(text, marks)
    starts = [start for start, _ in hidden]
    position = 0
    while position < len(text):
        at = bisect_right(starts, position) - 1
        if at >= 0 and position < hidden[at][1]:
            position = hidden[at][1]
            continue
        char = text[position]
        if char == "\n" or char == "\t" or unicodedata.category(char) not in _NOTHING_TO_SEE:
            # Full-width letters and digits look like the plain ones, spaced out.
            wide = "\N{FULLWIDTH EXCLAMATION MARK}" <= char <= "\N{FULLWIDTH TILDE}"
            yield position, chr(ord(char) - 0xFEE0) if wide else char
        position += 1


def show(part: Part, text: str, marks: list[Mark] | None = None, tokens: float = 300) -> Shown:
    """One part of an email without what its reader doesn't see, cut after about `tokens`."""
    kept: list[str] = []
    at: list[int] = []
    spent = 0.0
    breaks = 0
    for position, char in _seen(text, marks or []):
        if char.isspace():
            newline = char in "\n\N{LINE SEPARATOR}\N{PARAGRAPH SEPARATOR}" and part == "text"
            if newline:
                while kept and kept[-1] == " ":
                    kept.pop()
                    at.pop()
                breaks += 1
                if breaks > 2 or not kept:
                    continue
                char = "\n"
            elif not kept or kept[-1] in " \n":
                continue
            elif char not in "\N{NO-BREAK SPACE}\N{NARROW NO-BREAK SPACE}\N{THIN SPACE}":
                char = " "
        else:
            breaks = 0
        spent += _cost(char)
        if spent > tokens:
            _drop_last_word(kept, at)
            return Shown(part, "".join(kept), at, cut=True)
        kept.append(char)
        at.append(position)
    return Shown(part, "".join(kept), at)


def _drop_last_word(kept: list[str], at: list[int]) -> None:
    """Take off a word that the cut went through, so that ₹1,499 can't end as ₹1,4."""
    for back in range(1, min(len(kept), _LONGEST_WORD) + 1):
        if kept[-back].isspace():
            del kept[-back:]
            del at[-back:]
            return
    # Chinese and Thai have no spaces between words, so there a letter ends one.
    while kept and not kept[-1].isspace() and (kept[-1].isascii() or not kept[-1].isalpha()):
        kept.pop()
        at.pop()


def email_view(message: dict[str, Any], tokens: float = MAX_TOKENS) -> Email:
    """The view of a message as `InboxStore.get_message` returns it."""
    return Email(
        sender=show("sender", message["from_name"]),
        address=show("address", message["from_addr"]),
        subject=show("subject", message["subject"]),
        text=show("text", message["text"], message["marks"], tokens),
        sent=datetime.fromisoformat(message["date"]).date() if message["date"] else None,
    )
