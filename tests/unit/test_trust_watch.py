"""The connections that the guard doesn't make (trust/watch.py)."""

import asyncio
import socket
import sqlite3
import sys
from collections.abc import Iterator
from contextlib import suppress

import httpx
import pytest

from quietpost.trust import guard, ledger, watch
from quietpost.trust.ledger import Connection, Ledger

from ._fake_internet import FakeInternet, Site, site

PUBLIC = "93.184.215.14"


@pytest.fixture
def internet(monkeypatch: pytest.MonkeyPatch) -> FakeInternet:
    monkeypatch.setattr("httpx._utils.getproxies", dict)
    fake = FakeInternet()
    fake.names["api.example"] = [PUBLIC]
    fake.install(monkeypatch)
    return fake


@pytest.fixture
def web(internet: FakeInternet) -> Iterator[Site]:
    with site() as server:
        internet.host(PUBLIC, 80, server)
        yield server


@pytest.fixture
def watched(internet: FakeInternet) -> Iterator[None]:
    """After the fake internet, so that the watcher sees the call before it is redirected."""
    watch.start()
    yield
    watch.stop()


def recorded() -> list[Connection]:
    watch.stop()  # writes what is waiting
    return [entry.connection for entry in reversed(ledger.current().entries(100))]


OTHER = Connection(PUBLIC, 80, PUBLIC, "internet", "other")


def _connect(address: tuple[str, int]) -> None:
    with socket.socket() as sock, suppress(OSError):
        sock.connect(address)


def test_a_librarys_own_connection_is_recorded(watched: None, web: Site) -> None:
    with httpx.Client() as client:
        assert client.get(f"http://{PUBLIC}/").text == "hello"

    assert recorded() == [OTHER]


async def test_a_plugins_async_client_is_recorded(watched: None, web: Site) -> None:
    """On Windows asyncio connects without telling Python's audit hooks."""
    async with httpx.AsyncClient() as client:
        assert (await client.get(f"http://{PUBLIC}/")).text == "hello"

    assert recorded() == [OTHER]


async def test_pythons_own_calls_are_seen(monkeypatch: pytest.MonkeyPatch) -> None:
    """The same without the fake internet: a real connect, to a server on this computer."""
    monkeypatch.setattr(watch, "place_of", lambda address: "internet")
    with site() as server:
        watch.start()
        try:
            await asyncio.to_thread(_connect, ("127.0.0.1", server.port))
            _, writer = await asyncio.open_connection("127.0.0.1", server.port)
            writer.close()
        finally:
            seen = [(c.host, c.port, c.purpose) for c in recorded()]

    # At least these: on Windows, asyncio's own wake-up socket pair connects too.
    assert seen.count(("127.0.0.1", server.port, "other")) == 2


def test_a_name_is_kept_as_it_was_given(watched: None) -> None:
    _connect(("api.example", 443))

    assert recorded() == [Connection("api.example", 443, "", "internet", "other")]


async def test_the_guards_connections_are_recorded_once(watched: None, web: Site) -> None:
    async with guard.async_client(guard.WEB_PAGES) as client:
        await client.get("http://api.example/")
    await asyncio.to_thread(_get_with_the_sync_client)

    assert [entry.purpose for entry in recorded()] == ["web-page", "web-page"]


def _get_with_the_sync_client() -> None:
    with guard.client(guard.WEB_PAGES) as client:
        client.get("http://api.example/")


def test_a_mail_connection_is_recorded_once(
    internet: FakeInternet, watched: None, web: Site
) -> None:
    internet.names["mail.example"] = [PUBLIC]
    guard.connect(guard.mail_route("mail.example", 80), "mail.example", 80, 5).close()

    assert recorded() == [Connection("mail.example", 80, PUBLIC, "internet", "mail")]


def test_connections_that_stay_here_are_left_out(watched: None) -> None:
    with socket.create_server(("127.0.0.1", 0)) as listener:
        socket.create_connection(listener.getsockname()).close()
    with socket.socket() as sock:
        watch._hook("socket.connect", (sock, ("localhost", 80)))
        watch._hook("socket.connect", (sock, ("nowhere.example", 80)))
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as udp:
        # Connecting a UDP socket sends nothing. Libraries do it to learn their own address.
        watch._hook("socket.connect", (udp, (PUBLIC, 80)))

    assert recorded() == []


def test_a_strange_socket_does_no_harm(watched: None) -> None:
    watch._hook("socket.connect", (object(), ("x",)))
    watch._hook("open", ("file", "r", 0))
    _connect((PUBLIC, 80))

    assert recorded() == [OTHER]


def test_a_failure_to_record_ends_neither_the_watch_nor_the_connection(
    watched: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    real, calls = Ledger.record, []

    def record(self: Ledger, connection: Connection) -> None:
        calls.append(connection)
        if len(calls) == 1:
            raise sqlite3.OperationalError("database is locked")
        real(self, connection)

    monkeypatch.setattr(Ledger, "record", record)
    _connect((PUBLIC, 80))
    _connect((PUBLIC, 80))

    assert recorded() == [OTHER]
    assert len(calls) == 2


def test_nothing_is_recorded_before_the_start_or_after_the_end(internet: FakeInternet) -> None:
    _connect((PUBLIC, 80))
    watch.start()
    watch.start()  # twice does no harm
    watch.stop()
    watch.stop()
    _connect((PUBLIC, 80))

    assert ledger.current().entries(10) == []


@pytest.mark.skipif(sys.platform != "win32", reason="only Windows has it")
def test_asyncio_is_put_back_as_it_was() -> None:
    if sys.platform == "win32":  # for the type checker, which skipif doesn't tell
        from asyncio.windows_events import IocpProactor

        before = IocpProactor.connect
        watch.start()
        assert IocpProactor.connect is not before
        watch.stop()
        assert IocpProactor.connect is before


def test_an_event_loop_that_connects_in_c_is_named(monkeypatch: pytest.MonkeyPatch) -> None:
    class Loop:
        pass

    Loop.__module__ = "uvloop"
    warnings: list[str] = []
    monkeypatch.setattr(watch, "_running_loop", Loop)
    monkeypatch.setattr(watch.logger, "warning", lambda event, **kwargs: warnings.append(event))
    watch.start()
    watch.stop()

    assert warnings == ["connections_not_all_seen"]


async def test_asyncios_own_loop_gives_no_warning(monkeypatch: pytest.MonkeyPatch) -> None:
    warnings: list[str] = []
    monkeypatch.setattr(watch.logger, "warning", lambda event, **kwargs: warnings.append(event))
    watch.start()
    watch.stop()

    assert warnings == []
