"""The guard on outbound connections (trust/guard.py), over real sockets on this computer."""

import asyncio
import socket
import sqlite3
import ssl
import threading
import time
from collections.abc import Iterator
from ipaddress import ip_address
from typing import Any

import httpcore
import httpx
import pytest

from quietpost.exceptions import QuietpostModelError
from quietpost.models.openai_compat import OpenAICompatibleProvider
from quietpost.models.provider import Message, OllamaProvider
from quietpost.network import look_up
from quietpost.tools.builtin.web_fetch import WebFetchTool
from quietpost.trust import guard, ledger
from quietpost.trust.ledger import Connection

from ._fake_internet import FakeInternet, Site, site

PUBLIC = "93.184.215.14"
OTHER = "151.101.1.69"
LAN = "192.168.7.20"
# Making one takes about 0.3 s, and httpx makes one for every client that isn't given one.
TLS = ssl.create_default_context()


@pytest.fixture
def internet(monkeypatch: pytest.MonkeyPatch) -> FakeInternet:
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY"):
        monkeypatch.delenv(name, raising=False)
        monkeypatch.delenv(name.lower(), raising=False)
    # A proxy in this computer's own settings would be used too.
    monkeypatch.setattr("httpx._utils.getproxies", dict)
    fake = FakeInternet()
    fake.install(monkeypatch)
    return fake


@pytest.fixture
def web() -> Iterator[Site]:
    with site() as server:
        yield server


@pytest.fixture(params=["client", "async_client"])
def get(request: pytest.FixtureRequest) -> Any:
    """GET with either kind of client: both have to follow the same rules."""

    def with_client(route: guard.Route, url: str, **options: Any) -> httpx.Response:
        with guard.client(route, verify=TLS, **options) as client:
            return client.get(url)

    def with_async_client(route: guard.Route, url: str, **options: Any) -> httpx.Response:
        async def fetch() -> httpx.Response:
            async with guard.async_client(route, verify=TLS, **options) as client:
                return await client.get(url)

        return asyncio.run(fetch())

    return with_client if request.param == "client" else with_async_client


def recorded() -> list[Connection]:
    """The record, oldest first, once it is checked to be whole."""
    assert ledger.current().first_broken() is None
    return [entry.connection for entry in reversed(ledger.current().entries(100))]


def test_a_connection_is_recorded_and_made_to_the_address_that_was_checked(
    internet: FakeInternet, web: Site, get: Any
) -> None:
    internet.names["news.example"] = [PUBLIC]
    internet.host(PUBLIC, 80, web)

    assert get(guard.WEB_PAGES, "http://News.Example./story").text == "hello"

    assert recorded() == [Connection("news.example", 80, PUBLIC, "internet", "web-page")]
    assert internet.connected == [(PUBLIC, 80)]
    # The site still gets its name, not the address.
    assert web.hosts == ["news.example."]
    assert internet.looked_up == ["news.example"]


def test_a_connection_to_this_computer_is_not_recorded(
    internet: FakeInternet, web: Site, get: Any
) -> None:
    url = f"http://127.0.0.1:{web.port}/api/tags"

    assert get(guard.model_route(url), url).text == "hello"
    assert recorded() == []


def test_a_model_server_on_the_local_network_is_recorded(
    internet: FakeInternet, web: Site, get: Any
) -> None:
    internet.names["gpu-box"] = [LAN]
    internet.host(LAN, 11434, web)

    get(guard.model_route("http://gpu-box:11434"), "http://gpu-box:11434/api/tags")

    assert recorded() == [Connection("gpu-box", 11434, LAN, "local-network", "model")]


@pytest.mark.parametrize(
    "url", ["http://elsewhere.example:11434/", "http://127.0.0.1:11435/", "http://127.0.0.1/"]
)
def test_a_client_for_one_server_reaches_no_other(
    internet: FakeInternet, get: Any, url: str
) -> None:
    with pytest.raises(httpx.ConnectError) as caught:
        get(guard.model_route("http://127.0.0.1:11434"), url)

    assert "isn't 127.0.0.1:11434, the only address allowed here" in str(
        guard.refusal(caught.value)
    )
    # Not even the name went out, to a DNS server.
    assert internet.looked_up == []
    assert internet.connected == []
    (entry,) = recorded()
    assert (entry.allowed, entry.place, entry.address) == (False, "unknown", "")


def test_a_model_server_that_moved_to_the_internet_is_refused(
    internet: FakeInternet, get: Any
) -> None:
    """The check when Quietpost starts can't see a name that points elsewhere later."""
    internet.names["gpu-box"] = [LAN, PUBLIC]

    with pytest.raises(httpx.ConnectError) as caught:
        get(guard.model_route("http://gpu-box:11434"), "http://gpu-box:11434/api/chat")

    assert f"gpu-box ({PUBLIC}) is a public internet address" in str(guard.refusal(caught.value))
    assert internet.connected == []
    assert recorded() == [Connection("gpu-box", 11434, PUBLIC, "internet", "model", allowed=False)]


@pytest.mark.parametrize(
    ("addresses", "place"),
    [
        (["127.0.0.1"], "this-computer"),
        (["0.0.0.0"], "this-computer"),
        (["::1"], "this-computer"),
        (["::ffff:127.0.0.1"], "this-computer"),
        (["192.168.1.1"], "local-network"),
        (["169.254.169.254"], "local-network"),
        (["100.64.0.9"], "local-network"),
        (["fd00::1"], "local-network"),
        # One bad address is enough: which one is reached isn't in the site's hands.
        ([PUBLIC, "10.0.0.1"], "local-network"),
    ],
)
def test_a_web_page_leads_to_no_private_address(
    internet: FakeInternet, get: Any, addresses: list[str], place: str
) -> None:
    internet.names["tricky.example"] = addresses

    with pytest.raises(httpx.ConnectError) as caught:
        get(guard.WEB_PAGES, "http://tricky.example/")

    assert "local or private network address" in str(guard.refusal(caught.value))
    assert internet.connected == []
    (entry,) = recorded()
    # Python 3.12 writes ::ffff:127.0.0.1 as ::ffff:7f00:1.
    address = str(ip_address(addresses[-1]))
    assert (entry.allowed, entry.place, entry.address) == (False, place, address)


async def test_web_fetch_cannot_be_rebound_to_this_computer(
    internet: FakeInternet, web: Site
) -> None:
    """A name that is public when it is checked and 127.0.0.1 when it is used (#41)."""
    with site("the secret") as local:
        turns = [[PUBLIC], ["127.0.0.1"]] * 10
        internet.names["rebind.example"] = lambda: turns.pop(0)
        internet.host(PUBLIC, local.port, web)
        tool = WebFetchTool()
        try:
            result = await tool.execute(url=f"http://rebind.example:{local.port}/")
        finally:
            await tool.aclose()

        assert local.requests == []
    assert "secret" not in result.output
    assert not result.success
    assert "local or private network" in (result.error or "")
    assert [entry.allowed for entry in recorded()] == [False]


async def test_web_fetch_checks_the_name_that_it_connects_to(
    internet: FakeInternet, web: Site
) -> None:
    """Python's lookup knows a host with an ß under one name and httpx under another."""
    with site("the secret") as local:
        internet.names["strasse.example"] = [PUBLIC]
        internet.names["xn--strae-oqa.example"] = ["127.0.0.1"]
        internet.host(PUBLIC, local.port, web)
        tool = WebFetchTool()
        try:
            result = await tool.execute(url=f"http://straße.example:{local.port}/")
        finally:
            await tool.aclose()

        assert local.requests == []
    assert "strasse.example" in internet.looked_up  # the first check, by the other name
    assert not result.success
    assert "local or private network" in (result.error or "")


async def test_web_fetch_does_not_take_a_failed_lookup_for_a_public_address(
    internet: FakeInternet,
) -> None:
    """The name can't be looked up when it is checked, and is 127.0.0.1 when it is used."""
    with site("the secret") as local:
        looked_up = 0

        def answer() -> list[str]:
            nonlocal looked_up
            looked_up += 1
            if looked_up == 1:
                raise socket.gaierror(11001, "try again")
            return ["127.0.0.1"]

        internet.names["flaky.example"] = answer
        tool = WebFetchTool()
        try:
            result = await tool.execute(url=f"http://flaky.example:{local.port}/")
        finally:
            await tool.aclose()

        assert local.requests == []
    assert looked_up > 1
    assert not result.success
    assert "local or private network" in (result.error or "")


async def test_web_fetch_records_the_page_and_a_refused_redirect(
    internet: FakeInternet,
) -> None:
    with site(redirect="http://127.0.0.1:11434/api/tags") as page:
        internet.names["news.example"] = [PUBLIC]
        internet.host(PUBLIC, 80, page)
        tool = WebFetchTool()
        try:
            result = await tool.execute(url="http://news.example/a")
        finally:
            await tool.aclose()

    assert not result.success
    assert "redirect target" in (result.error or "")
    kept = recorded()
    assert [entry.allowed for entry in kept] == [True] * (len(kept) - 1) + [False]
    assert kept[0] == Connection("news.example", 80, PUBLIC, "internet", "web-page")
    assert kept[-1] == Connection(
        "127.0.0.1", 11434, "127.0.0.1", "this-computer", "web-page", allowed=False
    )


def test_a_connection_that_cannot_be_recorded_is_not_made(
    internet: FakeInternet, web: Site, get: Any
) -> None:
    internet.names["news.example"] = [PUBLIC]
    internet.host(PUBLIC, 80, web)
    ledger.current().path.write_bytes(b"this is no database" * 100)

    with pytest.raises(httpx.ConnectError) as caught:
        get(guard.WEB_PAGES, "http://news.example/")

    assert "couldn't add the connection to its record" in str(guard.refusal(caught.value))
    assert internet.connected == []


def test_a_refusal_that_cannot_be_recorded_is_still_one(internet: FakeInternet, get: Any) -> None:
    ledger.current().path.write_bytes(b"this is no database" * 100)

    with pytest.raises(httpx.ConnectError) as caught:
        get(guard.WEB_PAGES, "http://10.0.0.1/")

    assert "10.0.0.1 is a local or private network address." in str(guard.refusal(caught.value))


def test_the_next_address_is_tried_when_one_does_not_answer(
    internet: FakeInternet, web: Site, get: Any
) -> None:
    # IPv4 goes first: on a network without IPv6, the other one can take seconds to fail.
    internet.names["two.example"] = ["2606:2800:21f:cb07::1", OTHER, PUBLIC]
    internet.host(PUBLIC, 80, web)

    assert get(guard.WEB_PAGES, "http://two.example/").text == "hello"

    assert [entry.address for entry in recorded()] == [OTHER, PUBLIC]
    assert internet.connected == [(OTHER, 80), (PUBLIC, 80)]


def test_an_address_given_twice_is_tried_once(internet: FakeInternet, get: Any) -> None:
    internet.names["twice.example"] = [OTHER, OTHER]

    with pytest.raises(httpx.ConnectError) as caught:
        get(guard.WEB_PAGES, "http://twice.example/")

    assert guard.refusal(caught.value) is None
    assert internet.connected == [(OTHER, 80)]


def test_a_link_local_address_keeps_its_zone(monkeypatch: pytest.MonkeyPatch) -> None:
    """Without it, connecting to a model server at such an address fails."""
    found = (socket.AF_INET6, socket.SOCK_STREAM, 6, "", ("fe80::1", 0, 0, 7))
    monkeypatch.setattr(socket, "getaddrinfo", lambda *args, **kwargs: [found])

    (address,) = look_up("gpu-box.local") or []

    assert str(address) == "fe80::1%7"
    assert guard.place_of(address) == "local-network"


def test_an_address_that_never_answers_leaves_time_for_the_next(
    internet: FakeInternet, web: Site, get: Any
) -> None:
    shares: list[float] = []

    real = guard._Time.share

    def share(self: guard._Time, tries: int = 1) -> float | None:
        left = real(self, tries)
        assert left is not None
        shares.append(left)
        return left

    internet.names["three.example"] = [OTHER, "1.1.1.1", PUBLIC]
    internet.host(PUBLIC, 80, web)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(guard._Time, "share", share)
        get(guard.WEB_PAGES, "http://three.example/", timeout=9.0)

    first, second, third = shares[-3:]
    assert 2.5 < first <= 3.0
    assert 3.5 < second <= 4.5
    assert 6.0 < third <= 9.0


def test_an_unknown_name_is_an_ordinary_failure(internet: FakeInternet, get: Any) -> None:
    with pytest.raises(httpx.ConnectError) as caught:
        get(guard.WEB_PAGES, "http://nowhere.example/")

    assert guard.refusal(caught.value) is None
    assert recorded() == []


def test_a_lookup_that_hangs_ends_with_the_timeout(internet: FakeInternet) -> None:
    release = threading.Event()

    def hang() -> list[str]:
        release.wait(20)
        return [PUBLIC]

    internet.names["slow.example"] = hang

    async def fetch() -> float:
        started = time.monotonic()
        async with guard.async_client(guard.WEB_PAGES, timeout=0.2) as client:
            with pytest.raises(httpx.ConnectTimeout, match=r"looking up slow\.example"):
                await client.get("http://slow.example/")
        release.set()
        return time.monotonic() - started

    assert asyncio.run(fetch()) < 5


def test_https_names_the_site_and_not_the_address(internet: FakeInternet, get: Any) -> None:
    """The certificate is checked against the name, so the pinned address changes nothing."""
    greeting: list[bytes] = []
    with socket.create_server(("127.0.0.1", 0)) as listener:

        def answer() -> None:
            conn, _ = listener.accept()
            with conn:
                greeting.append(conn.recv(4096))

        thread = threading.Thread(target=answer)
        thread.start()
        internet.names["haveibeenpwned.com"] = [PUBLIC]
        internet.host(PUBLIC, 443, listener.getsockname()[1])
        with pytest.raises(httpx.TransportError):
            get(guard.BREACH_LIST, "https://haveibeenpwned.com/api/v3/breaches")
        thread.join()

    assert b"haveibeenpwned.com" in greeting[0]
    assert recorded() == [Connection("haveibeenpwned.com", 443, PUBLIC, "internet", "breach-list")]


@pytest.mark.parametrize(
    ("scheme", "port"), [("http", 80), ("https", 443)], ids=["request", "tunnel"]
)
def test_a_request_through_a_proxy_is_recorded_as_one(
    internet: FakeInternet,
    web: Site,
    get: Any,
    monkeypatch: pytest.MonkeyPatch,
    scheme: str,
    port: int,
) -> None:
    """A proxy on this computer sends the request on, so it is recorded like any other."""
    proxy = f"127.0.0.1:{web.port}"
    monkeypatch.setattr("httpx._utils.getproxies", lambda: {scheme: f"http://{proxy}"})
    internet.names["news.example"] = [PUBLIC]

    if scheme == "http":
        assert get(guard.WEB_PAGES, "http://news.example/").text == "hello"
        assert web.requests == ["http://news.example/"]
    else:
        with pytest.raises(httpx.ProxyError):  # this "proxy" makes no tunnels
            get(guard.WEB_PAGES, "https://news.example/")

    assert recorded() == [Connection("news.example", port, "", "proxy", "web-page", proxy=proxy)]
    assert internet.connected == []


def test_a_proxy_on_the_local_network_makes_one_entry(
    internet: FakeInternet, web: Site, get: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The connection to the proxy and the request it passes on are one thing."""
    monkeypatch.setattr("httpx._utils.getproxies", lambda: {"http": "http://proxy.lan:3128"})
    internet.names |= {"proxy.lan": [LAN], "news.example": [PUBLIC]}
    internet.host(LAN, 3128, web)

    assert get(guard.WEB_PAGES, "http://news.example/").text == "hello"

    assert recorded() == [
        Connection("news.example", 80, "", "proxy", "web-page", proxy="proxy.lan:3128")
    ]
    assert internet.connected == [(LAN, 3128)]


def test_a_proxy_is_no_way_around_the_rules(
    internet: FakeInternet, web: Site, get: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("httpx._utils.getproxies", lambda: {"http": f"http://127.0.0.1:{web.port}"})
    internet.names["router.example"] = ["192.168.1.1"]

    with pytest.raises(httpx.ConnectError) as caught:
        get(guard.WEB_PAGES, "http://router.example/")
    assert "local or private network address" in str(guard.refusal(caught.value))

    with pytest.raises(httpx.ConnectError) as caught:
        get(guard.BREACH_LIST, "http://elsewhere.example/")
    assert "isn't haveibeenpwned.com:443" in str(guard.refusal(caught.value))

    assert web.requests == []
    assert [entry.allowed for entry in recorded()] == [False, False]


def test_a_proxy_that_cannot_be_recorded_gets_no_request(
    internet: FakeInternet, web: Site, get: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("httpx._utils.getproxies", lambda: {"http": f"http://127.0.0.1:{web.port}"})
    internet.names["news.example"] = [PUBLIC]
    ledger.current().path.write_bytes(b"this is no database" * 100)

    with pytest.raises(httpx.ConnectError, match="couldn't add the connection"):
        get(guard.WEB_PAGES, "http://news.example/")
    assert web.requests == []


def test_no_client_when_httpx_cannot_be_guarded(monkeypatch: pytest.MonkeyPatch) -> None:
    """A later httpx could keep its connection pool elsewhere. Then nothing may connect."""

    class Moved(httpx.HTTPTransport):
        def __init__(self) -> None:
            super().__init__()
            self._connections = self.__dict__.pop("_pool")

    class AsyncMoved(httpx.AsyncHTTPTransport):
        def __init__(self) -> None:
            super().__init__()
            self._connections = self.__dict__.pop("_pool")

    with pytest.raises(RuntimeError, match="can't check the connections"):
        guard.client(guard.WEB_PAGES, transport=Moved())
    with pytest.raises(RuntimeError, match="can't check the connections"):
        guard.async_client(guard.WEB_PAGES, transport=AsyncMoved())


def test_a_unix_socket_is_no_way_out() -> None:
    with (
        guard.client(guard.WEB_PAGES, transport=httpx.HTTPTransport(uds="/tmp/x")) as client,
        pytest.raises(NotImplementedError),
    ):
        client.get("http://news.example/")


@pytest.mark.parametrize("kind", [OllamaProvider, OpenAICompatibleProvider])
async def test_a_model_error_says_that_quietpost_refused(
    internet: FakeInternet, kind: type[OllamaProvider] | type[OpenAICompatibleProvider]
) -> None:
    """Not "start Ollama", which wouldn't help."""
    internet.names["gpu-box"] = [PUBLIC]
    provider = kind("http://gpu-box:11434")
    try:
        with pytest.raises(QuietpostModelError, match="is a public internet address"):
            await provider.complete("qwen2.5:7b", [Message(role="user", content="hi")])
    finally:
        await provider.aclose()
    assert internet.connected == []


@pytest.mark.parametrize(
    ("endpoint", "expected"),
    [
        ("http://127.0.0.1:4317", []),
        ("http://jaeger:4317", [Connection("jaeger", 4317, LAN, "local-network", "traces")]),
        ("jaeger:4317", [Connection("jaeger", 4317, LAN, "local-network", "traces")]),
        # Not there yet, but gRPC keeps trying.
        ("http://later:4317", [Connection("later", 4317, "", "unknown", "traces")]),
    ],
)
def test_trace_export_is_recorded_before_it_starts(
    internet: FakeInternet, endpoint: str, expected: list[Connection]
) -> None:
    internet.names["jaeger"] = [LAN]

    guard.announce("traces", endpoint)

    assert recorded() == expected


def test_refusal_finds_the_guards_words_behind_other_errors() -> None:
    try:
        try:
            raise guard.Refused("because")
        except httpcore.ConnectError as error:
            raise httpx.ConnectError("x") from error
    except httpx.ConnectError as error:
        wrapped = QuietpostModelError("y")
        wrapped.__cause__ = error
    assert guard.refusal(wrapped) == "because"
    assert guard.refusal(sqlite3.Error("z")) is None


# --- A connection for another protocol (guard.connect)


def _talk(route: guard.Route, host: str, port: int) -> bytes:
    with guard.connect(route, host, port, 5) as conn:
        conn.sendall(b"GET / HTTP/1.0\r\nHost: x\r\n\r\n")
        return conn.recv(8)


def test_a_mail_connection_is_recorded_and_made_to_the_address_that_was_checked(
    internet: FakeInternet, web: Site
) -> None:
    internet.names["mail.example"] = [PUBLIC]
    internet.host(PUBLIC, 993, web)
    assert _talk(guard.mail_route("MAIL.example.", 993), "Mail.example", 993) == b"HTTP/1.0"
    assert internet.connected == [(PUBLIC, 993)]
    assert internet.looked_up == ["mail.example"]
    assert recorded() == [Connection("mail.example", 993, PUBLIC, "internet", "mail")]


def test_a_mail_connection_goes_nowhere_else(internet: FakeInternet) -> None:
    internet.names["mail.example"] = [PUBLIC]
    route = guard.mail_route("mail.example", 993)
    for host, port in (("other.example", 993), ("mail.example", 25)):
        with pytest.raises(guard.Refused, match="the only address allowed"):
            guard.connect(route, host, port, 5)
    assert internet.connected == []
    assert [c.allowed for c in recorded()] == [False, False]


def test_a_mail_connection_tries_every_address(internet: FakeInternet, web: Site) -> None:
    internet.names["mail.example"] = [OTHER, PUBLIC]
    internet.host(PUBLIC, 993, web)
    assert _talk(guard.mail_route("mail.example", 993), "mail.example", 993) == b"HTTP/1.0"
    assert [c.address for c in recorded()] == [OTHER, PUBLIC]


def test_a_mail_connection_that_cant_be_made(internet: FakeInternet) -> None:
    internet.names["mail.example"] = [OTHER]
    with pytest.raises(ConnectionRefusedError):
        guard.connect(guard.mail_route("mail.example", 993), "mail.example", 993, 5)
    with pytest.raises(OSError, match="can't be looked up"):
        guard.connect(guard.mail_route("gone.example", 993), "gone.example", 993, 5)


def test_a_mail_connection_that_cant_be_recorded_isnt_made(internet: FakeInternet) -> None:
    internet.names["mail.example"] = [PUBLIC]
    ledger.current().path.write_bytes(b"this is no database" * 100)
    with pytest.raises(guard.Refused, match="couldn't add"):
        guard.connect(guard.mail_route("mail.example", 993), "mail.example", 993, 5)
    assert internet.connected == []


@pytest.mark.parametrize("address", [PUBLIC, LAN, "169.254.1.1"])
def test_only_this_computer_means_only_this_computer(internet: FakeInternet, address: str) -> None:
    internet.names["bridge"] = [address]
    with pytest.raises(guard.Refused, match="has to be encrypted"):
        guard.connect(guard.mail_route("bridge", 143, only_here=True), "bridge", 143, 5)
    assert internet.connected == []


def test_this_computer_is_reached_without_a_record(internet: FakeInternet, web: Site) -> None:
    route = guard.mail_route("localhost", web.port, only_here=True)
    assert _talk(route, "localhost", web.port) == b"HTTP/1.0"
    assert recorded() == []
