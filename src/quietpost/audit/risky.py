"""Senders that look risky: those whose mail fails a check that code can make.

The checks are the signals in inbox/signals.py. This module groups what they flagged by
sender, so that one sender with forty emails is one entry. Mail that the mail provider
already put in Spam or Trash is left out.

A name you know on an address you don't is kept apart (`only_new_address`): on real mail
every one that was read was the same person or company at another address.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, datetime
from os.path import commonprefix
from typing import Any

from quietpost.audit.waiting import usable_date
from quietpost.domains import registrable_domain
from quietpost.inbox.store import InboxStore

# What a message can fail, the most telling first.
REASONS = (
    "lookalike-domain",  # its domain imitates one the owner gets mail from
    "failed-sender-check",  # DMARC failed: its domain says it didn't send this
    "forged-results",  # it arrived with a results header under the owner's server's name
    "owner-in-name",  # its display name shows the owner's own address or domain
    "ai-text",  # its text gives orders to an AI
    "copied-name",  # its display name is a contact's, and the address isn't
)
_LOOKALIKE = frozenset({"edit-distance", "confusable", "mixed-script"})
_OUTSIDE_INBOX = frozenset({"Spam", "Trash"})


@dataclass(frozen=True)
class RiskySender:
    """One address with at least one flagged message."""

    from_name: str  # as in the newest flagged message: outside text
    from_addr: str
    reasons: tuple[str, ...]  # of REASONS, in that order
    imitates: str  # the domain or address it resembles, or ""
    messages: int  # how many were flagged
    subject: str  # of the newest flagged message: outside text
    date: str
    message_id: int  # the row id of the newest flagged message

    @property
    def marked(self) -> list[tuple[int, int]]:
        """The characters of the address that make it look like the other one."""
        if "lookalike-domain" not in self.reasons:
            return []
        return lookalike_characters(self.from_addr, self.imitates)

    @property
    def only_new_address(self) -> bool:
        """Whether a known name on a new address is all there is to say."""
        return self.reasons == ("copied-name",)


def risk_reasons(signals: dict[str, Any]) -> tuple[str, ...]:
    """What one message fails, of REASONS and in that order."""
    lookalike = set(signals["lookalike_reasons"])
    checks = {
        "lookalike-domain": bool(lookalike & _LOOKALIKE),
        "failed-sender-check": signals["dmarc"] == "fail",
        "forged-results": "extra-trusted-results" in signals["auth_warnings"],
        "owner-in-name": "owner-in-name" in lookalike,
        "ai-text": bool(signals["ai_text"]),
        "copied-name": "display-name" in lookalike,
    }
    return tuple(reason for reason in REASONS if checks[reason])


def lookalike_characters(address: str, imitates: str) -> list[tuple[int, int]]:
    """Which characters of `address` make its domain look like another: [start, end)
    ranges. Of a name in another script, the whole xn-- part."""
    whole = address.rpartition("@")[2]
    domain = registrable_domain(whole)
    if not whole.lower().endswith(domain):
        return []
    begin = len(address) - len(domain)
    name = domain.partition(".")[0]
    if name.startswith("xn--"):
        return [(begin, begin + len(name))]
    other = registrable_domain(imitates.rpartition("@")[2])
    if not other or other == domain:
        return []
    if len(domain) == len(other):
        differ = [i for i, pair in enumerate(zip(domain, other, strict=True)) if len(set(pair)) > 1]
        return [(begin + i, begin + i + 1) for i in differ]
    # One has a character more. Where the shorter one lacks it, its neighbours are marked.
    head = len(commonprefix([domain, other]))
    tail = min(len(commonprefix([domain[::-1], other[::-1]])), min(len(domain), len(other)) - head)
    start, end = head, len(domain) - tail
    if start == end:
        start, end = max(0, start - 1), min(len(domain), end + 1)
    return [(begin + start, begin + end)]


def risky_senders(store: InboxStore, now: datetime | None = None) -> list[RiskySender]:
    """The senders with a flagged message: the most telling reason first, then the
    newest."""
    now = now or datetime.now(UTC)
    columns = ("from_name", "from_addr", "subject", "date", "gm_labels")
    flagged: dict[str, list[tuple[str, int, dict[str, Any]]]] = defaultdict(list)
    reasons: dict[str, set[str]] = defaultdict(set)
    imitates: dict[str, str] = {}
    for row, s in zip(store.iter_messages(columns), store.iter_signals(), strict=True):
        found = risk_reasons(s)
        if not found or _OUTSIDE_INBOX & set(row["gm_labels"]):
            continue
        address = row["from_addr"]
        when = usable_date(row["date"], now)
        flagged[address].append((when.isoformat() if when else "", row["id"], row))
        reasons[address].update(found)
        if s["lookalike_of"]:
            imitates[address] = s["lookalike_of"]
    results = []
    for address, messages in flagged.items():
        date, row_id, newest = max(messages, key=lambda m: m[:2])
        results.append(
            RiskySender(
                from_name=newest["from_name"],
                from_addr=address,
                reasons=tuple(r for r in REASONS if r in reasons[address]),
                imitates=imitates.get(address, ""),
                messages=len(messages),
                subject=newest["subject"],
                date=date,
                message_id=row_id,
            )
        )
    results.sort(key=lambda r: (r.date, r.message_id), reverse=True)
    return sorted(results, key=lambda r: REASONS.index(r.reasons[0]))
