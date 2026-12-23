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
from typing import Any

from quietpost.audit.waiting import usable_date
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
    def only_new_address(self) -> bool:
        """Whether a known name on a new address is all there is to say."""
        return self.reasons == ("copied-name",)


def _reasons(signals: dict[str, Any]) -> set[str]:
    lookalike = set(signals["lookalike_reasons"])
    checks = {
        "lookalike-domain": bool(lookalike & _LOOKALIKE),
        "failed-sender-check": signals["dmarc"] == "fail",
        "forged-results": "extra-trusted-results" in signals["auth_warnings"],
        "owner-in-name": "owner-in-name" in lookalike,
        "ai-text": bool(signals["ai_text"]),
        "copied-name": "display-name" in lookalike,
    }
    return {reason for reason, failed in checks.items() if failed}


def risky_senders(store: InboxStore, now: datetime | None = None) -> list[RiskySender]:
    """The senders with a flagged message: the most telling reason first, then the
    newest."""
    now = now or datetime.now(UTC)
    columns = ("from_name", "from_addr", "subject", "date", "gm_labels")
    flagged: dict[str, list[tuple[str, int, dict[str, Any]]]] = defaultdict(list)
    reasons: dict[str, set[str]] = defaultdict(set)
    imitates: dict[str, str] = {}
    for row, s in zip(store.iter_messages(columns), store.iter_signals(), strict=True):
        found = _reasons(s)
        if not found or _OUTSIDE_INBOX & set(row["gm_labels"]):
            continue
        address = row["from_addr"]
        when = usable_date(row["date"], now)
        flagged[address].append((when.isoformat() if when else "", row["id"], row))
        reasons[address] |= found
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
