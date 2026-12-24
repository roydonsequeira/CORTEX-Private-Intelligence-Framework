"""The record of connections over HTTP (api/routes/connections.py)."""

import sqlite3
from collections.abc import AsyncIterator
from datetime import datetime, timedelta
from typing import Any

import httpx
import pytest
import pytest_asyncio

from quietpost.api.server import create_app
from quietpost.trust import ledger
from quietpost.trust.ledger import Connection

PAGE = Connection("example.com", 443, "93.184.215.14", "internet", "web-page")
REFUSED = Connection("router.lan", 80, "192.168.1.1", "local-network", "web-page", allowed=False)


@pytest_asyncio.fixture
async def client() -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=create_app(), raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://localhost:8000") as opened:
        yield opened


async def ok(client: httpx.AsyncClient, path: str) -> dict[str, Any]:
    response = await client.get(path)
    assert response.status_code == 200, response.text
    found: dict[str, Any] = response.json()
    return found


async def test_a_new_setup_has_an_empty_record(client: httpx.AsyncClient) -> None:
    path = ledger.current().path

    assert await ok(client, "/connections") == {
        "made": 0,
        "refused": 0,
        "today": 0,
        "first": None,
        "last": None,
        "entries": [],
        "more": False,
        "broken_at": None,
        "file": str(path),
    }
    assert await ok(client, "/connections/totals") == {"made": 0, "refused": 0, "today": 0}
    assert not path.exists()


async def test_the_record_comes_newest_first_and_in_parts(client: httpx.AsyncClient) -> None:
    for connection in (PAGE, REFUSED, PAGE):
        ledger.current().record(connection)

    first = await ok(client, "/connections?limit=2")
    assert [entry["id"] for entry in first["entries"]] == [3, 2]
    assert first["more"] is True
    assert (first["made"], first["refused"], first["today"]) == (2, 1, 2)
    newest, refused = first["entries"]
    assert refused.pop("at") <= newest.pop("at")
    assert refused == {"id": 2, **vars(REFUSED)}

    rest = await ok(client, "/connections?limit=2&before=2")
    assert [entry["id"] for entry in rest["entries"]] == [1]
    assert rest["more"] is False
    assert [rest["first"], rest["last"]] == [rest["entries"][0]["at"], first["last"]]


async def test_today_starts_at_midnight_on_this_computer(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    midnight = datetime.now().astimezone().replace(hour=0, minute=0, second=0, microsecond=0)

    class Clock(datetime):
        when = midnight

        @classmethod
        def now(cls, tz: Any = None) -> "Clock":
            return cls.fromtimestamp(cls.when.timestamp(), tz)

    monkeypatch.setattr(ledger, "datetime", Clock)
    for when in (midnight - timedelta(seconds=1), midnight, midnight + timedelta(minutes=1)):
        Clock.when = when
        ledger.current().record(PAGE)

    assert await ok(client, "/connections/totals") == {"made": 3, "refused": 0, "today": 2}


async def test_a_changed_entry_is_named(client: httpx.AsyncClient) -> None:
    for _ in range(3):
        ledger.current().record(PAGE)
    with sqlite3.connect(ledger.current().path) as db:
        db.execute("DROP TRIGGER connections_never_change")
        db.execute("UPDATE connections SET host = 'innocent.example' WHERE id = 2")
    db.close()

    assert (await ok(client, "/connections"))["broken_at"] == 2


async def test_a_damaged_record_is_said_to_be_one(client: httpx.AsyncClient) -> None:
    path = ledger.current().path
    path.write_bytes(b"this is no database" * 100)

    for route in ("/connections", "/connections/totals"):
        response = await client.get(route)
        assert response.status_code == 500
        detail = response.json()["detail"]
        assert "The record of connections can't be read" in detail
        assert "connects to no other computer" in detail
        assert str(path) in detail


@pytest.mark.parametrize("route", ["/connections", "/connections/totals"])
async def test_only_quietposts_own_pages_get_the_record(
    client: httpx.AsyncClient, route: str
) -> None:
    """It says which sites were fetched and when, so another local page mustn't read it."""
    elsewhere = await client.get(route, headers={"Origin": "http://localhost:5555"})
    assert elsewhere.status_code == 403
    assert (await client.get(route, headers={"Sec-Fetch-Site": "cross-site"})).status_code == 403
    own = await client.get(route, headers={"Origin": "http://localhost:8000"})
    assert own.status_code == 200
    assert own.headers["cache-control"] == "no-store"


@pytest.mark.parametrize("query", ["limit=0", "limit=501", "before=0", "limit=x"])
async def test_a_wrong_part_is_refused(client: httpx.AsyncClient, query: str) -> None:
    assert (await client.get(f"/connections?{query}")).status_code == 422
