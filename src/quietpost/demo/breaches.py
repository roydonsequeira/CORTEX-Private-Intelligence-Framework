"""A made-up breach list for the demo mailbox.

No real breach can match its organisations, which are all under `.example`. The entries
say nothing about any real company, so the demo must never show them under the name of
the real catalogue.
"""

from __future__ import annotations

import random
from datetime import date, timedelta
from typing import Any

from quietpost.inbox.store import BreachRow

_DATA = (
    ["Email addresses", "Passwords"],
    ["Email addresses", "Names", "Phone numbers"],
    ["Email addresses", "Names", "Physical addresses", "Purchases"],
)
# One organisation in this many has a breach.
_ONE_IN = 8


def made_up_breaches(labels: dict[str, Any]) -> list[BreachRow]:
    """Breaches of some of the organisations in a synthetic mailbox's labels, all dated
    within its year. The same labels always give the same list."""
    rng = random.Random(f"demo-breaches-{labels['seed']}")
    end = date.fromisoformat(labels["end"])
    organisations = sorted((d["domain"], d["name"]) for d in labels["domains"])
    chosen = rng.sample(organisations, max(2, len(organisations) // _ONE_IN))
    return [
        (
            f"Demo{number}",
            name,
            domain,
            (end - timedelta(days=rng.randint(30, 300))).isoformat(),
            rng.randint(20, 4_000) * 1_000,
            rng.choice(_DATA),
            # One that nobody has confirmed, because the page has to say so.
            number != 1,
        )
        for number, (domain, name) in enumerate(sorted(chosen))
    ]
