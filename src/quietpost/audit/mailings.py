"""Newsletters and other mailing lists, and the ones the owner never opens.

Gmail's export labels each message "Opened" or "Unread". Mail from elsewhere carries
neither, and an account set to another language may name the labels in it: such a
message counts as unknown, never as unopened.
"""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from quietpost.audit.waiting import usable_date
from quietpost.domains import registrable_domain
from quietpost.inbox.store import InboxStore

# A list has to have sent this many unopened messages before it counts as never opened.
MIN_UNOPENED = 3
# Mail with one List-Id from this many senders is a discussion, not a newsletter.
DISCUSSION_SENDERS = 3
_LIST_ID = re.compile(r"<([^<>\s]{1,255})>\s*$")
_MAILTO = re.compile(r"mailto:([^<>\s?@]{1,64}@[^<>\s?,]{1,255})", re.IGNORECASE)
_ONE_CLICK = re.compile(r"list-unsubscribe\s*=\s*one-click", re.IGNORECASE)
_OUTSIDE_INBOX = frozenset({"Spam", "Trash"})


@dataclass(frozen=True)
class MailingList:
    """One list the owner is on."""

    name: str  # the sender's most common display name: outside text
    address: str  # the most common sender address
    domain: str
    list_id: str  # what names the list in the newest message; see list_key
    discussion: bool
    messages: int
    opened: int
    unopened: int  # the rest carry no label that says
    first: str
    last: str
    unsubscribe: str  # "one-click", "link", "email" or "none"; from the newest message
    message_id: int  # the row id of the newest message

    @property
    def never_opened(self) -> bool:
        return self.opened == 0 and self.unopened >= MIN_UNOPENED


def list_id(header: str) -> str:
    """The identifier in a List-Id header (RFC 2919), in lower case, or ""."""
    match = _LIST_ID.search(header)
    return (match.group(1) if match else header.strip()).lower()[:255]


def list_key(row: dict[str, Any]) -> str:
    """What names the list a message came through: its List-Id, or else the address that
    List-Unsubscribe says to write to. Yahoo Groups and other old lists have only that."""
    identifier = list_id(row["list_id"])
    if identifier:
        return identifier
    match = _MAILTO.search(row["list_unsubscribe"])
    return match.group(1).lower() if match else ""


def list_host(key: str) -> str:
    """The registrable domain of the list's host."""
    return registrable_domain(key.rpartition("@")[2])


def unsubscribe_method(list_unsubscribe: str, post: str) -> str:
    """How the List-Unsubscribe headers let someone leave (RFC 2369 and RFC 8058)."""
    links = [part.strip(" <>\t").lower() for part in list_unsubscribe.split(",")]
    if any(link.startswith("https://") for link in links) and _ONE_CLICK.search(post):
        return "one-click"
    if any(link.startswith(("https://", "http://")) for link in links):
        return "link"
    return "email" if any(link.startswith("mailto:") for link in links) else "none"


def discussion_lists(rows: list[tuple[str, str]]) -> set[str]:
    """The lists that several senders write to, from (list_key, sender address) pairs."""
    senders: dict[str, set[str]] = defaultdict(set)
    for identifier, address in rows:
        if identifier:
            senders[identifier].add(address)
    return {i for i, addresses in senders.items() if len(addresses) >= DISCUSSION_SENDERS}


_COLUMNS = (
    "from_name",
    "from_addr",
    "date",
    "gm_labels",
    "list_id",
    "list_unsubscribe",
    "list_unsubscribe_post",
    "precedence",
)


def _on_a_list(row: dict[str, Any]) -> bool:
    return bool(
        row["list_id"]
        or row["list_unsubscribe"]
        or row["precedence"].strip().lower() in ("bulk", "list")
    )


def mailing_lists(store: InboxStore, now: datetime | None = None) -> list[MailingList]:
    """Every list that sent the owner mail, the one with the most messages first.

    A newsletter is one sender address, whatever its List-Id: some mailing services
    write a new one for each issue. A discussion list is one List-Id with many senders.
    """
    now = now or datetime.now(UTC)
    rows = []
    for row, s in zip(store.iter_messages(_COLUMNS), store.iter_signals(), strict=True):
        if s["sender"] == "bulk" and _on_a_list(row) and not _OUTSIDE_INBOX & set(row["gm_labels"]):
            row["key"] = list_key(row)
            rows.append(row)
    discussions = discussion_lists([(r["key"], r["from_addr"]) for r in rows])
    groups: dict[tuple[bool, str], list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        shared = row["key"] in discussions
        groups[(shared, row["key"] if shared else row["from_addr"])].append(row)
    found = [_describe(key[0], group, now) for key, group in groups.items()]
    return sorted(found, key=lambda m: (-m.messages, m.address, m.list_id))


def _describe(discussion: bool, group: list[dict[str, Any]], now: datetime) -> MailingList:
    dated = sorted(
        ((when, row["id"]) for row in group if (when := usable_date(row["date"], now))),
    )
    newest_id = dated[-1][1] if dated else group[-1]["id"]
    newest = next(row for row in group if row["id"] == newest_id)
    address = _most_common(row["from_addr"] for row in group)
    labels = [set(row["gm_labels"]) for row in group]
    opened = sum("Opened" in found for found in labels)
    return MailingList(
        name=newest["key"] if discussion else _most_common(r["from_name"] for r in group),
        address=address,
        domain=list_host(newest["key"] if discussion else address),
        list_id=newest["key"],
        discussion=discussion,
        messages=len(group),
        opened=opened,
        unopened=sum("Unread" in found and "Opened" not in found for found in labels),
        first=dated[0][0].isoformat() if dated else "",
        last=dated[-1][0].isoformat() if dated else "",
        unsubscribe=unsubscribe_method(newest["list_unsubscribe"], newest["list_unsubscribe_post"]),
        message_id=newest_id,
    )


def _most_common(values: Any) -> str:
    counts = Counter(v for v in values if v)
    return min(counts, key=lambda v: (-counts[v], v)) if counts else ""


def never_opened(lists: list[MailingList]) -> list[MailingList]:
    return [found for found in lists if found.never_opened]
