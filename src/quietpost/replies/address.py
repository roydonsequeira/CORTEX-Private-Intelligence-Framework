"""Who a reply goes to, and when Quietpost doesn't address one.

A reply has one receiver. An email can name another address for answers in its Reply-To header,
which mail programs use without showing it, and fraudsters put their own there under a sender
that looks right. So when the two differ, both are returned and the owner has to choose.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Collection
from dataclasses import dataclass, field
from typing import Any, Literal
from urllib.parse import quote

from quietpost.audit.risky import risk_reasons
from quietpost.inbox.signals import is_no_reply
from quietpost.reader.view import show

# Why a reply gets no address. Its text can be copied all the same.
Stop = Literal[
    "lookalike-domain",
    "failed-sender-check",
    "forged-results",
    "owner-in-name",
    "ai-text",  # these five as audit/risky.py says them
    "mailing-list",
    "automatic",  # no person wrote it
    "no-reply-address",
    "no-address",
    "reply-to-unknown",  # read before Quietpost kept Reply-To
    "not-checked",  # the mailbox was never analysed
]
_STOPPING_RISKS: tuple[Stop, ...] = (
    "lookalike-domain",
    "failed-sender-check",
    "forged-results",
    "owner-in-name",
    "ai-text",
)
# Of signals["sender_reasons"].
_LIST_REASONS = frozenset({"list-id", "list-unsubscribe", "precedence"})

# Chromium on Windows doesn't hand a link of more than 2,048 characters to another program.
MAX_MAILTO = 2_000
_MAX_SUBJECT = 300
_USABLE = re.compile(r"[^\s@<>()\[\]{},;:\"\\]{1,64}@[^\s@<>()\[\]{},;:\"\\]{1,255}")
_ANSWERS = re.compile(r"\s*(?:re|aw|sv|antw)\s{0,2}(?:\[\d{1,3}\])?\s{0,2}:", re.IGNORECASE)
_MESSAGE_ID = re.compile(r"<[!-;=?-~]{3,250}>")


@dataclass(frozen=True)
class Receiver:
    """Where an answer to an email would go."""

    # Where the email came from, then what else its Reply-To names. With more than one, the
    # owner has to choose. Empty when there is a reason not to address a reply.
    addresses: list[str]
    stops: list[Stop]
    # A name that the owner knows, on an address they don't.
    new_address: bool
    subject: str
    # The owner's address that the email was sent to, or "".
    own_address: str
    # The Message-ID of the email, so that mail programs keep the conversation together.
    in_reply_to: str = field(default="", repr=False)


def receiver(
    message: dict[str, Any], signals: dict[str, Any] | None, own: Collection[str] = ()
) -> Receiver:
    """Who an answer to a stored message goes to. `own` are the owner's addresses."""
    named = [message["from_addr"], *(message["reply_to"] or [])]
    usable = [a for a in dict.fromkeys(named) if _is_usable(a) and a not in own]
    addresses = [a for a in usable if not is_no_reply(a)]
    risks = risk_reasons(signals) if signals else ()
    reasons = set(signals["sender_reasons"]) if signals else set()
    stops: list[Stop] = [risk for risk in _STOPPING_RISKS if risk in risks]
    checks: tuple[tuple[Stop, bool], ...] = (
        ("mailing-list", bool(reasons & _LIST_REASONS)),
        ("automatic", "auto-submitted" in reasons),
        ("no-reply-address", bool(usable) and not addresses),
        ("no-address", not usable),
        ("reply-to-unknown", message["reply_to"] is None),
        ("not-checked", signals is None),
    )
    stops += [stop for stop, holds in checks if holds]
    ids = _MESSAGE_ID.search(message["message_id"])
    return Receiver(
        addresses=[] if stops else addresses,
        stops=stops,
        new_address="copied-name" in risks,
        subject=answer_subject(message["subject"]),
        own_address=next((a for a in (*message["to_addrs"], *message["cc_addrs"]) if a in own), ""),
        in_reply_to=ids[0] if ids else "",
    )


def _is_usable(address: str) -> bool:
    """Whether it is one address, and all of it can be seen."""
    return bool(_USABLE.fullmatch(address)) and not any(
        unicodedata.category(char).startswith("C") for char in address
    )


def answer_subject(subject: str) -> str:
    shown = show("subject", subject).text[:_MAX_SUBJECT].strip()
    return shown if _ANSWERS.match(shown) else f"Re: {shown}".strip()


def mailto(to: Receiver, address: str, text: str) -> str | None:
    """A link that opens the owner's own mail program with the reply in it, or None when the
    address isn't one of the receiver's or the link is too long. It sends nothing."""
    if address not in to.addresses:
        return None
    fields = {"subject": to.subject, "body": "\r\n".join(text.splitlines())}
    if to.in_reply_to:
        fields["In-Reply-To"] = to.in_reply_to
    query = "&".join(f"{name}={quote(value, safe='')}" for name, value in fields.items())
    link = f"mailto:{quote(address, safe='@')}?{query}"
    return link if len(link) <= MAX_MAILTO else None
