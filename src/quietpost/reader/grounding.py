"""Checks a model's answer about an email against the email (rule I5).

The model can't write a sum or a date: code finds them, and the model says which is which.
So a figure in a `Reading` is always one that the email holds. The one thing the model
writes itself is the seller's name, and it is kept only if the email has those words.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Any, get_args

from quietpost.reader.values import Amount, Day, Period, names_period
from quietpost.reader.view import Email, Quote, Shown

# What the email is about. The words are the model's vocabulary, so they are plain.
KINDS = {
    "payment": "money was paid or taken: a receipt, a confirmed order, a debit notice",
    "bill": "asks the owner to pay: a bill, an invoice, a card statement",
    "upcoming": "a payment will be taken later: a renewal notice, a debit to come",
    "refund": "money came back or will come back",
    "price_change": "a notice that a plan the owner already has will cost more or less",
    "started": "a subscription, a trial or a standing payment was set up",
    "cancelled": "a subscription ended or was cancelled",
    "other": "anything else: an advertisement, a newsletter, a conversation, a delivery, an "
    "account message, a reminder",
}
# The kind that a sum with this role stands for, the surest first. One sum is an easier
# question than a whole email: with the first prompt the model got 121 of 122 sums right and
# called 8 of 64 payments something else.
_KIND_OF_SUM = {
    "refund": "refund",
    "new_price": "price_change",
    "due": "bill",
    "paid": "payment",
    "upcoming": "upcoming",
    "limit": "started",
}
SUM_ROLES = {
    "paid": "the total of a receipt or an order, or what was taken from an account",
    "due": "the total to pay on a bill",
    "minimum": "the least that must be paid now",
    "upcoming": "what will be taken later",
    "refund": "what comes back",
    "limit": "the most that may be taken",
    "new_price": "the price after a change",
    "old_price": "the price until now, before a change or a discount",
    "price": "a price in an advertisement or an offer",
    "part": "one part of a total: an item, tax, a fee, a discount",
    "other": "anything else",
}
DAY_ROLES = {
    "paid": "when the money was paid or taken, or the order made",
    "due": "the last day to pay",
    "upcoming": "when money will be taken",
    "paid_until": "the end of the time that was paid for",
    "issued": "when the bill or statement was made",
    "starts": "when something starts",
    "other": "anything else",
}
REPORTERS = {
    "seller": "the company that gets the money",
    "bank": "a bank or a payment service that moved the owner's money to another company",
    "nobody": "the email isn't about a payment",
}
PERIODS: tuple[str, ...] = get_args(Period)
MAX_SELLER_CHARS = 60


class AnswerError(ValueError):
    """The model's answer isn't in the shape that was asked for."""


@dataclass(frozen=True)
class Sum:
    """A sum of money that the email names."""

    role: str
    value: Decimal
    currency: str
    quote: Quote


@dataclass(frozen=True)
class Date:
    """A date that the email names."""

    role: str
    value: date
    quote: Quote


@dataclass(frozen=True)
class Reading:
    """What one email says about money."""

    kind: str
    # "seller" or "bank": a receipt and the bank's notice can be about the same payment.
    reported_by: str | None
    # Who is paid, in the email's own words. A sender can write any name here.
    seller: Quote | None
    sums: list[Sum]
    dates: list[Date]
    period: str | None
    # Only the first part of the email, or not all its sums and dates, went to the model.
    cut: bool
    # What was left out and why, as "field: reason". It never holds words of the email.
    dropped: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class Found:
    """The sums and dates of an email, under the names that the model knows them by."""

    sums: dict[str, tuple[Shown, Amount]]
    dates: dict[str, tuple[Shown, Day]]
    cut: bool


def checked(answer: Any, found: Found, email: Email) -> Reading:
    """The reading that an answer gives, with everything the email doesn't bear out left out.

    Raises AnswerError when the answer has another shape than the one asked for.
    """
    if not isinstance(answer, dict) or not _is_one_of(answer.get("kind"), KINDS):
        raise AnswerError("no kind that is known")
    dropped: list[str] = []
    kind = answer["kind"]
    sums: list[Sum] = []
    for name, role in _roles(answer, "sums", SUM_ROLES, set(found.sums), dropped):
        part, amount = found.sums[name]
        if amount.value is None:
            dropped.append("sum: can be read in two ways")
        else:
            quote = part.quote(amount.start, amount.end)
            sums.append(Sum(role, amount.value, amount.currency, quote))
    if kind in ("other", "started"):
        roles = {s.role for s in sums}
        kind = next((k for role, k in _KIND_OF_SUM.items() if role in roles), kind)
    dates: list[Date] = []
    for name, role in _roles(answer, "dates", DAY_ROLES, set(found.dates), dropped):
        part, day = found.dates[name]
        if day.value is None:
            dropped.append("date: can be read in two ways")
        else:
            # A friend's "tell me by Friday" is no day to pay.
            quote = part.quote(day.start, day.end)
            dates.append(Date("other" if kind == "other" else role, day.value, quote))
    reporter = answer.get("reported_by")
    if kind == "other" or reporter not in ("seller", "bank"):
        reporter = None
    seller = None if kind == "other" else _seller(answer.get("seller"), email, dropped)
    if seller and reporter == "bank" and kind != "bill" and _is_sender(seller, email):
        # The sender is either the bank or the one who is paid. The model is better at names.
        dropped.append("reported_by: the seller sent the email")
        reporter = "seller"
    return Reading(
        kind=kind,
        reported_by=reporter,
        seller=seller,
        sums=sums,
        dates=dates,
        period=_period(answer.get("period"), email, dropped),
        cut=email.cut or found.cut,
        dropped=dropped,
    )


def _is_one_of(word: Any, known: Iterable[str]) -> bool:
    """Whether a part of the answer, which can be of any type, is one of the known words."""
    return isinstance(word, str) and word in known


def _roles(
    answer: dict[str, Any], key: str, roles: dict[str, str], names: set[str], dropped: list[str]
) -> list[tuple[str, str]]:
    """The pairs of name and role in one part of the answer that can be used."""
    given = answer.get(key, {})
    if not isinstance(given, dict):
        raise AnswerError(f"{key} isn't an object")
    kept: list[tuple[str, str]] = []
    for name, role in given.items():
        if name not in names:
            dropped.append(f"{key}: not in the email")
        elif not _is_one_of(role, roles):
            dropped.append(f"{key}: no such role")
        else:
            kept.append((name, role))
    dropped += [f"{key}: not answered"] * len(names - given.keys())
    return kept


def _seller(name: Any, email: Email, dropped: list[str]) -> Quote | None:
    if name is None or name == "":
        return None
    quote = find_words(name, email) if isinstance(name, str) else None
    if quote is None:
        dropped.append("seller: not in the email")
    return quote


def _is_sender(name: Quote, email: Email) -> bool:
    return name.text.casefold() in email.sender.text.casefold()


def find_words(name: str, email: Email) -> Quote | None:
    """Where the email has these words, or None. Capitals and spacing may differ."""
    words = name.split()
    if not words or len(name) > MAX_SELLER_CHARS or not any(ch.isalpha() for ch in name):
        return None
    if any(mark in name for mark in ("://", "@")):
        return None
    pattern = re.compile(
        r"(?<!\w)" + r"\s+".join(re.escape(word) for word in words) + r"(?!\w)", re.IGNORECASE
    )
    for part in email.parts:
        match = pattern.search(part.text)
        if match and "\n" not in match[0]:
            return part.quote(*match.span())
    return None


def _period(period: Any, email: Email, dropped: list[str]) -> str | None:
    if period in (None, "", "none"):
        return None
    if not _is_one_of(period, PERIODS):
        dropped.append("period: no such period")
        return None
    if not any(names_period(part.text, period) for part in (email.subject, email.text)):
        dropped.append("period: not in the email")
        return None
    return str(period)
