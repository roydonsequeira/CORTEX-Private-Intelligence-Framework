"""Who has the owner's data: the organisations whose mail shows they know the owner.

An account email or a receipt shows an account; a newsletter or a notice shows that the
organisation has at least the address. People aren't organisations, and neither is a
sender that fails its checks, imitates another or landed in spam.
"""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import UTC, datetime

from quietpost.audit.mailings import discussion_lists, list_host, list_key
from quietpost.audit.waiting import usable_date
from quietpost.domains import is_mail_provider, registrable_domain
from quietpost.inbox.signals import is_no_reply, is_role_address
from quietpost.inbox.store import InboxStore

# What a message shows, the strongest first.
EVIDENCE = ("account", "purchase", "mailing", "notice")
# Reasons that only a mailing system gives. An address such as billing@ is no proof.
_MACHINE_REASONS = frozenset(
    {"list-id", "list-unsubscribe", "precedence", "auto-submitted", "no-reply-address"}
)
_DELIVERY = re.compile(r"(?:postmaster|mailer-daemon|bounces?)[^@]*@", re.IGNORECASE)
_MAILING_REASONS = frozenset({"list-id", "list-unsubscribe", "precedence"})
_OUTSIDE_INBOX = frozenset({"Spam", "Trash"})


@dataclass(frozen=True)
class Organisation:
    """One organisation, by its registrable domain."""

    domain: str
    name: str  # the display name it uses most: outside text
    evidence: tuple[str, ...]  # of EVIDENCE, the strongest first
    messages: int
    first: str
    last: str
    message_id: int  # the row id of the newest message with the strongest evidence

    @property
    def has_account(self) -> bool:
        """Whether its mail shows an account or a purchase, not only an address."""
        return self.evidence[0] in ("account", "purchase")


@dataclass
class _Found:
    names: Counter[str] = field(default_factory=Counter)
    kinds: Counter[str] = field(default_factory=Counter)
    newest: dict[str, tuple[str, int]] = field(default_factory=dict)
    dates: list[str] = field(default_factory=list)
    proven: bool = False


def organisations(store: InboxStore, now: datetime | None = None) -> list[Organisation]:
    """The organisations that write to the owner: those with an account first, then by
    the number of messages."""
    now = now or datetime.now(UTC)
    columns = ("from_name", "from_addr", "date", "gm_labels", "list_id", "list_unsubscribe")
    rows = []
    own: set[str] = set()
    for row, s in zip(store.iter_messages(columns), store.iter_signals(), strict=True):
        if s["sender"] == "owner":
            own.add(registrable_domain(row["from_addr"].rpartition("@")[2]))
        else:
            rows.append((row, s))
    discussions = discussion_lists([(list_key(r), r["from_addr"]) for r, _ in rows])
    # Mail from the owner's own organisation is work, not a service they signed up to.
    own = {domain for domain in own if not is_mail_provider(domain)}

    found: dict[str, _Found] = defaultdict(_Found)
    for row, s in rows:
        if (
            s["sender"] == "person"
            or (s["sender"] == "unknown" and not s["account"])
            or s["lookalike_reasons"]
            or s["ai_text"]
            or s["dmarc"] == "fail"
            or _OUTSIDE_INBOX & set(row["gm_labels"])
        ):
            continue
        key, address = list_key(row), row["from_addr"]
        machine = bool(_MACHINE_REASONS & set(s["sender_reasons"]))
        if key in discussions:
            # The list's host has the address; those who write on the list don't.
            domain, kind, name = list_host(key), "mailing", key
        elif _DELIVERY.match(address) or not (machine or s["account"] or is_role_address(address)):
            # A report about mail the owner sent, or someone who writes for themselves.
            continue
        else:
            domain, name = registrable_domain(address.rpartition("@")[2]), row["from_name"]
            if s["account"]:
                kind = "purchase" if s["account"] == "purchase" else "account"
            else:
                kind = "mailing" if _MAILING_REASONS & set(s["sender_reasons"]) else "notice"
        if not domain or "." not in domain or domain in own:
            continue
        if is_mail_provider(domain) and not (is_no_reply(address) or is_role_address(address)):
            continue
        entry = found[domain]
        entry.kinds[kind] += 1
        entry.proven |= machine or (kind == "account" and s["dmarc"] == "pass")
        if name:
            entry.names[name] += 1
        when = usable_date(row["date"], now)
        date = when.isoformat() if when else ""
        if date:
            entry.dates.append(date)
        entry.newest[kind] = max(entry.newest.get(kind, ("", 0)), (date, row["id"]))

    results = []
    for domain, entry in found.items():
        total = entry.kinds.total()
        if total < 2 and not entry.proven:
            # One message from billing@ or partners@ is how a pitch and a fake invoice look.
            continue
        evidence = tuple(kind for kind in EVIDENCE if entry.kinds[kind])
        results.append(
            Organisation(
                domain=domain,
                name=min(entry.names, key=lambda n: (-entry.names[n], n)) if entry.names else "",
                evidence=evidence,
                messages=total,
                first=min(entry.dates, default=""),
                last=max(entry.dates, default=""),
                message_id=entry.newest[evidence[0]][1],
            )
        )
    return sorted(results, key=lambda o: (not o.has_account, -o.messages, o.domain))
