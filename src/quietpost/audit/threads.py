"""Conversations, and what a message says in its own words.

Gmail's export names each message's thread. Other mail is joined by its Message-ID,
In-Reply-To and References headers, and a reply that has none by its subject and the
person it is with.
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

# Two messages with the same subject and the same person are one conversation when no
# more than this lies between them.
SUBJECT_GAP = timedelta(days=30)
# Own words looked at per message.
MAX_OWN_WORDS = 20_000

_PREFIX = re.compile(
    r"\s{0,20}(?:\[[^\]]{0,40}\]\s{0,5}|(?:re|fwd?|aw|wg|sv|vs|tr|rv)\s{0,3}(?:\[\d{1,3}\])?\s{0,3}:\s{0,5})",
    re.IGNORECASE,
)


def subject_key(subject: str) -> str:
    """The subject without "Re:", "Fwd:" and "[list]" in front, for comparing."""
    text = subject[:300]
    while match := _PREFIX.match(text):
        text = text[match.end() :]
    return " ".join(text.casefold().split())


@dataclass(frozen=True)
class Mail:
    """What grouping needs to know about one stored message."""

    id: int
    when: datetime | None
    message_id: str
    links: tuple[str, ...]  # the Message-IDs in In-Reply-To and References
    thread_id: str  # Gmail's, or ""
    subject: str
    people: frozenset[str]  # everyone on it but the owner


class _Groups:
    """Union-find over message rows."""

    def __init__(self) -> None:
        self._parent: dict[int, int] = {}

    def find(self, item: int) -> int:
        root = item
        while self._parent.setdefault(root, root) != root:
            root = self._parent[root]
        while self._parent[item] != root:
            self._parent[item], item = root, self._parent[item]
        return root

    def join(self, a: int, b: int) -> None:
        self._parent[self.find(b)] = self.find(a)


def conversations(mail: Iterable[Mail]) -> list[list[Mail]]:
    """Messages grouped into conversations, each in order of date.

    Messages without a usable date come first in theirs.
    """
    rows = list(mail)
    groups = _Groups()
    by_thread: dict[str, int] = {}
    by_message_id: dict[str, int] = {}
    for m in rows:
        groups.find(m.id)
        if m.thread_id:
            groups.join(by_thread.setdefault(m.thread_id, m.id), m.id)
        if m.message_id:
            by_message_id.setdefault(m.message_id, m.id)
    loose = []
    for m in rows:
        if m.thread_id:
            continue
        for link in m.links:
            if link in by_message_id:
                groups.join(by_message_id[link], m.id)
            else:
                # Two replies to a message that isn't here belong together too.
                by_message_id[link] = m.id
        if not m.links:
            loose.append(m)
    _join_by_subject(rows, loose, groups)

    found: dict[int, list[Mail]] = defaultdict(list)
    for m in rows:
        found[groups.find(m.id)].append(m)
    earliest = datetime.min.replace(tzinfo=UTC)
    return [sorted(g, key=lambda m: (m.when or earliest, m.id)) for g in found.values()]


def _join_by_subject(rows: list[Mail], loose: list[Mail], groups: _Groups) -> None:
    """Join each message that names no other to the one before it with the same subject
    and the same person."""
    if not loose:
        return
    wanted = {(subject_key(m.subject), person) for m in loose for person in m.people}
    same: dict[tuple[str, str], list[tuple[datetime, Mail]]] = defaultdict(list)
    for m in rows:
        if m.when is None or m.thread_id:
            continue
        key = subject_key(m.subject)
        for person in m.people:
            if (key, person) in wanted:
                same[(key, person)].append((m.when, m))
    for chain in same.values():
        chain.sort(key=lambda item: (item[0], item[1].id))
        for (before, a), (after, b) in zip(chain, chain[1:], strict=False):
            if after - before <= SUBJECT_GAP and not (a.links and b.links):
                groups.join(a.id, b.id)


# --- Own words -------------------------------------------------------------------

# A line that starts what the message quotes or forwards: everything after it was
# written by someone else, or earlier.
_QUOTE_START = re.compile(
    r"\s*(?:"
    r"-{2,}\s*(?:original message|forwarded (?:message|by\b.*)|original appointment)"
    r"|begin forwarded message|_{10,}\s*(?:reply separator\s*_{3,}\s*)?$|-{20,}\s*$"
    # "On Mon, 3 Mar 2026 at 10:00, Name <a@b> wrote:" and its German, French, Spanish,
    # Portuguese and Italian forms.
    r"|(?:on|am|le|el|em|il)\b.{4,200}\b(?:wrote|schrieb|a écrit|escribió|escreveu|ha scritto)\b.{0,60}:\s*$"
    # "name@host.example wrote:", with nothing in front.
    r"|\S{1,80}@\S{1,80}\s+wrote:\s*$"
    # The header block Outlook and Notes write above a quoted message.
    r"|\*?(?:from|to|von|de)\s?:\*?\s.{0,200}$"
    r")",
    re.IGNORECASE,
)
# "On ..., Name <a@b>" when the mail client broke the line before "wrote:".
_WROTE_AFTER = re.compile(
    r"\s*(?:.{0,80}\b)?(?:wrote|schrieb|a écrit|escribió):\s*$", re.IGNORECASE
)
_ON_DATE = re.compile(r"\s*(?:on|am|le|el)\b.{4,200}$", re.IGNORECASE)
# Notes puts the sender and the time on lines of their own above "To:".
_TO_LINE = re.compile(r"\s*(?:to|cc)\s?:", re.IGNORECASE)
_STAMP = re.compile(
    r"^.{0,120}\b\d{1,2}[/.-]\d{1,2}[/.-]\d{2,4}\s+(?:at\s+)?\d{1,2}:\d{2}(?::\d{2})?\s*(?:[ap]m)?\s*$",
    re.IGNORECASE,
)


# Notes writes this line itself when a message has a Reply-To.
_REPLY_TO = re.compile(r"\s*please respond to\b", re.IGNORECASE)


def own_words(text: str) -> str:
    """The part of a message its sender wrote: without quoted lines, the messages below
    it, or a signature after "-- "."""
    lines = text[: 4 * MAX_OWN_WORDS].splitlines()
    kept: list[str] = []
    for i, line in enumerate(lines):
        if line.rstrip() == "--" or line == "-- ":
            break
        if line.lstrip().startswith((">", "|")) or _REPLY_TO.match(line):
            continue
        if _QUOTE_START.match(line):
            break
        if _STAMP.match(line) and any(_TO_LINE.match(later) for later in lines[i + 1 : i + 5]):
            break
        following = lines[i + 1] if i + 1 < len(lines) else ""
        if _ON_DATE.match(line) and _WROTE_AFTER.match(following):
            break
        kept.append(line)
    return "\n".join(kept).strip()[:MAX_OWN_WORDS]
