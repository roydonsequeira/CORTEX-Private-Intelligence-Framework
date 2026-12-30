"""Finds what a reader could click, write to, call or pay: links, addresses and long numbers.

An email can try to put its own link or account into the owner's reply. A reply may have one
only when the owner typed it (checks.py), so this finds too much rather than too little.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Literal

from quietpost.domains import suffix_rules

ContactKind = Literal["link", "address", "number"]

# "https://...", "tel:...", and what a mail program makes a link of by itself.
_LINK = re.compile(
    r"\b(?:[a-z][a-z0-9+.-]{1,20}://|www\.|(?:mailto|tel|sms|upi|bitcoin|javascript|data):)\S+",
    re.I,
)
_IP_ADDRESS = re.compile(r"(?<![\w.])\d{1,3}(?:\.\d{1,3}){3}(?![\w.]*\d)(?::\d{1,5})?(?:/\S*)?")
# "pay.shop.example/x". Whether its end is one of the internet's is looked up.
_LABEL = r"[A-Za-z0-9_\-]|[^\x00-\x7f\s]"
_SITE = re.compile(
    rf"(?<![\w@.-])(?:(?:{_LABEL}){{1,63}}\.){{1,8}}(?P<end>(?:[A-Za-z]|[^\x00-\x7f\s]){{2,24}})"
    r"(?![\w-])(?:/\S*)?"
)
# Reserved names that only made-up mail uses.
_MADE_UP_ENDS = frozenset({"example", "test"})
# An email address, a UPI name such as "shop@okbank", or "@support" on a messenger.
_ADDRESS = re.compile(r"[^\s@<>()\[\]{},;:\"]{0,64}@[^\s@<>()\[\]{},;:\"]{2,255}")
# At least eight digits: a phone, a card or an account. Real sums and dates are left out by
# the caller, which knows them.
_LONG_NUMBER = re.compile(r"(?<![\w.,])\+?\(?\d(?:[ \N{NO-BREAK SPACE}().-]{0,2}\d){7,40}(?!\w)")
# An IBAN, an Indian branch code, and codes that mix letters and digits, such as a wallet's.
_IBAN = re.compile(r"\b[A-Z]{2}\d{2}(?: ?[A-Z0-9]{4}){2,7}(?: ?[A-Z0-9]{1,4})?\b")
_BRANCH = re.compile(r"\b[A-Z]{4}0[A-Z0-9]{6}\b")
_CODE = re.compile(r"\b(?=[A-Za-z_-]{0,128}\d)(?=[\d_-]{0,128}[A-Za-z])[A-Za-z0-9_-]{16,128}\b")


@dataclass(frozen=True)
class Contact:
    """A link, an address or a long number, at `start` to `end` of a text."""

    kind: ContactKind
    start: int
    end: int
    # The same for the same thing written with other spaces or capitals.
    key: str


def find_contacts(text: str) -> list[Contact]:
    """Every link, address and long number in `text`, in order. They can overlap."""
    found = [_contact("link", match) for match in _LINK.finditer(text)]
    found += [_contact("link", match) for match in _IP_ADDRESS.finditer(text)]
    found += [_contact("link", match) for match in _SITE.finditer(text) if _is_site(match["end"])]
    found += [_contact("address", match) for match in _ADDRESS.finditer(text)]
    for pattern in (_LONG_NUMBER, _IBAN, _BRANCH, _CODE):
        found += [_contact("number", match) for match in pattern.finditer(text)]
    return sorted(found, key=lambda contact: (contact.start, contact.end))


def _contact(kind: ContactKind, match: re.Match[str]) -> Contact:
    text = match[0].casefold().rstrip(".,;:!?)'\"")
    key = "".join(ch for ch in text if ch.isalnum()) if kind == "number" else text
    return Contact(kind, match.start(), match.end(), key)


def _is_site(end: str) -> bool:
    """Whether a name ends as an internet address does. "Friday.It" is a missing space."""
    if end != end.lower() and end != end.upper():
        return False
    return end.lower() in _MADE_UP_ENDS or _is_public_suffix(end.lower())


def _is_public_suffix(end: str) -> bool:
    rules = suffix_rules()
    try:
        name = end if end.isascii() else end.encode("idna").decode("ascii")
    except UnicodeError:
        return False
    return name in rules.exact or name in rules.wildcard


def foreign(text: str, own: str) -> Iterator[Contact]:
    """The contacts in `text` that the owner didn't type: `own` is what they did."""
    typed = {contact.key for contact in find_contacts(own)}
    return (contact for contact in find_contacts(text) if contact.key not in typed)
