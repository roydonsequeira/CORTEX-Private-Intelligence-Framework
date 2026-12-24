"""Known breaches of the organisations that have the owner's data.

The list of breaches is Have I Been Pwned's public catalogue. It is downloaded whole and
only when asked for, kept in the mail store, and compared here, so no address and no
domain from the mailbox is ever sent. A match says that an organisation was breached, not
that the owner was in it: checking an address would mean sending it.
"""

from __future__ import annotations

import json
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Any

import httpx

from quietpost import __version__
from quietpost.audit.footprint import Organisation
from quietpost.domains import registrable_domain
from quietpost.inbox.store import InboxStore
from quietpost.network import ssl_context
from quietpost.trust import guard

CATALOGUE_URL = "https://haveibeenpwned.com/api/v3/breaches"
# The data is under CC BY 4.0: wherever it is shown, name the source and link to it.
SOURCE = "Have I Been Pwned"
SOURCE_URL = "https://haveibeenpwned.com/"
# The catalogue was 1.1 MB in December 2026.
MAX_BYTES = 20 * 1024 * 1024
# Entries that aren't a breach of the domain they name.
_NOT_A_BREACH = ("IsFabricated", "IsSpamList", "IsMalware", "IsStealerLog")


class CatalogueError(RuntimeError):
    """The catalogue couldn't be downloaded or read. The stored copy is unchanged."""


@dataclass(frozen=True)
class Breach:
    name: str  # the catalogue's stable identifier
    title: str
    domain: str  # registrable
    breached: str  # an ISO date, often an estimate
    accounts: int
    data: tuple[str, ...]  # what was exposed, in the catalogue's words
    verified: bool


@dataclass(frozen=True)
class Match:
    """A breach of an organisation in the owner's footprint."""

    organisation: Organisation
    breach: Breach
    # Whether the owner already had mail from it when it was breached. False also when
    # the mailbox starts later than the account.
    known_before: bool


def _entry(item: Any) -> Breach | None:
    """One catalogue entry, or None when it names no site or isn't a breach of it."""
    if not isinstance(item, dict):
        raise TypeError("an entry isn't an object")
    domain = registrable_domain(str(item["Domain"]))
    if not domain or any(item.get(flag) for flag in _NOT_A_BREACH):
        return None
    classes = item["DataClasses"]
    if not isinstance(classes, list):
        raise TypeError("DataClasses isn't a list")
    return Breach(
        name=str(item["Name"]),
        title=str(item["Title"]),
        domain=domain,
        breached=date.fromisoformat(str(item["BreachDate"])).isoformat(),
        accounts=int(item["PwnCount"]),
        data=tuple(str(c) for c in classes),
        verified=item["IsVerified"] is True,
    )


def parse_catalogue(raw: bytes) -> tuple[list[Breach], int]:
    """The breaches that can be matched, and how many entries the catalogue has."""
    try:
        items = json.loads(raw)
        if not isinstance(items, list) or not items:
            raise TypeError("it isn't a list of breaches")
        entries = [_entry(item) for item in items]
    except (ValueError, KeyError, TypeError, RecursionError) as error:
        raise CatalogueError(f"The breach catalogue can't be read: {error}") from error
    return [entry for entry in entries if entry], len(items)


def _download(client: httpx.Client) -> bytes:
    with client.stream("GET", CATALOGUE_URL) as response:
        # A redirect would lead to another host, so it counts as a failure.
        if response.status_code != 200:
            raise CatalogueError(f"{SOURCE} answered HTTP {response.status_code}")
        body = bytearray()
        for chunk in response.iter_bytes():
            body += chunk
            if len(body) > MAX_BYTES:
                raise CatalogueError("The breach catalogue is larger than expected")
    return bytes(body)


def refresh_catalogue(store: InboxStore, client: httpx.Client | None = None) -> int:
    """Download the catalogue and keep it in the store. Returns the breaches it can match.

    This is the only thing in the audit that connects to anything, and it sends one
    request with nothing from the mailbox in it. On a failure the stored copy stays.
    """
    own = client or guard.client(
        guard.BREACH_LIST,
        timeout=30.0,
        follow_redirects=False,
        verify=ssl_context(),
        headers={"User-Agent": f"Quietpost/{__version__}"},
    )
    try:
        raw = _download(own)
    except httpx.HTTPError as error:
        why = guard.refusal(error) or f"Couldn't reach {SOURCE}: {error}"
        raise CatalogueError(why) from error
    finally:
        if client is None:
            own.close()
    breaches, entries = parse_catalogue(raw)
    known = store.catalogue_info()
    if known and entries < known["entries"] // 2:
        raise CatalogueError(
            f"The new breach catalogue has {entries} entries and the stored one "
            f"{known['entries']}, so the stored one was kept"
        )
    store.replace_catalogue(
        entries,
        (
            (b.name, b.title, b.domain, b.breached, b.accounts, list(b.data), b.verified)
            for b in breaches
        ),
    )
    return len(breaches)


def find_breaches(
    store: InboxStore, organisations: Iterable[Organisation], now: datetime | None = None
) -> list[Match]:
    """The known breaches of these organisations, the latest first.

    An organisation matches by its registrable domain only: one that was breached under
    another of its domains isn't found.
    """
    today = (now or datetime.now(UTC)).date().isoformat()
    by_domain: dict[str, list[Breach]] = defaultdict(list)
    for name, title, domain, breached, accounts, data, verified in store.catalogue():
        if breached <= today:
            by_domain[domain].append(
                Breach(name, title, domain, breached, accounts, tuple(data), verified)
            )
    found = [
        Match(
            organisation=organisation,
            breach=breach,
            known_before=bool(organisation.first) and organisation.first[:10] <= breach.breached,
        )
        for organisation in organisations
        for breach in by_domain.get(organisation.domain, ())
    ]
    return sorted(found, key=lambda m: (m.breach.breached, m.breach.name), reverse=True)
