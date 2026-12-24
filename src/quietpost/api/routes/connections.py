"""What left this computer, for the Trust page."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel

from quietpost.api.own_page import own_page_only
from quietpost.trust import ledger
from quietpost.trust.ledger import Place, Purpose

router = APIRouter(prefix="/connections", tags=["trust"], dependencies=[Depends(own_page_only)])


class Totals(BaseModel):
    """`made` and `refused` count the whole record, `today` the connections made since
    midnight on this computer."""

    made: int
    refused: int
    today: int


class ConnectionEntry(BaseModel):
    id: int
    at: str
    host: str
    port: int
    # "" when the address isn't known: see ledger.Connection.
    address: str
    place: Place
    purpose: Purpose
    proxy: str
    allowed: bool


class Connections(Totals):
    # When the first and the last connection were made.
    first: str | None
    last: str | None
    # The newest first.
    entries: list[ConnectionEntry]
    # Whether there are entries before the last one here.
    more: bool
    # The first entry that was changed or removed after it was written.
    broken_at: int | None
    # Where the record is.
    file: str


@contextmanager
def _readable() -> Iterator[ledger.Ledger]:
    record = ledger.current()
    try:
        yield record
    except (sqlite3.Error, OSError) as error:
        raise HTTPException(
            500,
            f"The record of connections can't be read: {error}. Until it can, Quietpost "
            "connects to no other computer. If the file is damaged, move it away and a new "
            f"one is started: {record.path}",
        ) from error


def _totals(record: ledger.Ledger) -> ledger.Totals:
    midnight = datetime.now().astimezone().replace(hour=0, minute=0, second=0, microsecond=0)
    return record.totals(midnight)


@router.get("/totals")
def totals() -> Totals:
    """The counts alone, for the line that every page shows."""
    with _readable() as record:
        found = _totals(record)
    return Totals(made=found.made, refused=found.refused, today=found.made_since)


@router.get("")
def connections(
    limit: Annotated[int, Query(ge=1, le=500)] = 50,
    before: Annotated[int | None, Query(ge=1)] = None,
) -> Connections:
    """The record, a part at a time, and whether it is as it was written."""
    with _readable() as record:
        found = _totals(record)
        # One more than asked for shows whether there are older ones.
        entries = record.entries(limit + 1, before)
        broken_at = record.first_broken()
    return Connections(
        made=found.made,
        refused=found.refused,
        today=found.made_since,
        first=found.first,
        last=found.last,
        entries=[
            ConnectionEntry(id=entry.id, at=entry.at, **vars(entry.connection))
            for entry in entries[:limit]
        ],
        more=len(entries) > limit,
        broken_at=broken_at,
        file=str(record.path),
    )
