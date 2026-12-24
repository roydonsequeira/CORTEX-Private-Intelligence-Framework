"""The way out for Quietpost's own connections.

`client` and `async_client` build an httpx client that can only connect where its route
allows. The rule is applied where the connection is made, not to the URL: the guard looks
the host up, checks every address, adds an entry to the record, and connects to an address
it checked. A name that points somewhere else a moment later changes nothing, and a
connection that can't be recorded isn't made. `connect` does the same for a protocol
other than HTTP.

Connections to this computer are checked but not recorded: nothing leaves by them.
"""

from __future__ import annotations

import asyncio
import socket
import sqlite3
import time
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any, Literal, NoReturn
from urllib.parse import urlsplit

import httpcore
import httpx
import structlog

from quietpost.network import IPAddress, is_public_address, look_up
from quietpost.trust import ledger
from quietpost.trust.ledger import Connection, Place, Purpose

logger = structlog.get_logger(__name__)

_DEFAULT_PORTS = {"http": 80, "https": 443}


class Refused(httpcore.ConnectError):
    """The guard didn't make a connection. The message is for the person using Quietpost."""


@dataclass(frozen=True)
class Route:
    """Where a client may connect, and what for."""

    purpose: Purpose
    # The one host and port, or None for any.
    to: tuple[str, int] | None = None
    # "public" keeps web pages off this computer and the local network. "local" keeps
    # mail off the internet. "here" is this computer alone.
    only: Literal["public", "local", "here"] | None = None
    # False for the connection to a proxy, where each request is recorded instead.
    recorded: bool = True


WEB_PAGES = Route("web-page", only="public")
BREACH_LIST = Route("breach-list", to=("haveibeenpwned.com", 443))
HTTPS_CHECK = Route("https-check", to=("example.com", 443))


def model_route(url: str) -> Route:
    """The route to the model server at `url`."""
    return Route("model", to=_target(url), only="local")


def mail_route(host: str, port: int, only_here: bool = False) -> Route:
    """The route to the mail server that the owner named, wherever that is."""
    return Route("mail", to=(_plain(host).lower(), port), only="here" if only_here else None)


def connect(route: Route, host: str, port: int, timeout: float) -> socket.socket:
    """A TCP connection, made only where `route` allows. Raises Refused or OSError."""
    left = _Time(timeout)
    host = host.lower()
    addresses = _admit(route, host, port)
    failure = OSError(f"{host} can't be looked up")
    for tried, address in enumerate(addresses):
        _record_direct(route, host, port, address)
        try:
            with _connecting():
                return socket.create_connection(
                    (str(address), port), left.share(len(addresses) - tried)
                )
        except OSError as error:
            failure = error
    raise failure


def client(route: Route, **options: Any) -> httpx.Client:
    """An httpx.Client that can only connect where `route` allows."""
    made = httpx.Client(**options)
    made._transport = _guarded(made._transport, route)
    made._mounts = {
        pattern: _guarded(transport, route) if transport else None
        for pattern, transport in made._mounts.items()
    }
    return made


def async_client(route: Route, **options: Any) -> httpx.AsyncClient:
    """An httpx.AsyncClient that can only connect where `route` allows."""
    made = httpx.AsyncClient(**options)
    made._transport = _async_guarded(made._transport, route)
    made._mounts = {
        pattern: _async_guarded(transport, route) if transport else None
        for pattern, transport in made._mounts.items()
    }
    return made


def check(route: Route, url: str) -> None:
    """Raise Refused, and record it, if `route` doesn't lead to `url`.

    Not needed for safety, since the client checks every connection. It lets a caller
    stop before the first request.
    """
    _admit(route, *_target(url))


def refusal(error: BaseException) -> str | None:
    """Why the guard refused, when that is what is behind `error`."""
    cause: BaseException | None = error
    while cause is not None:
        if isinstance(cause, Refused):
            return str(cause)
        cause = cause.__cause__
    return None


def announce(purpose: Purpose, endpoint: str) -> None:
    """Record a connection that a library opens outside Python, before it does.

    For trace export: gRPC opens its own sockets, and opens them again when they drop.
    Raises Refused when it can't be recorded, and then the library mustn't be started.
    """
    host, port = _target(endpoint)
    addresses = look_up(host)
    place = place_of(addresses[0]) if addresses else "unknown"
    address = str(addresses[0]) if addresses else ""
    _record(Connection(host, port, address, place, purpose))


# --- The rules


def _target(url: str) -> tuple[str, int]:
    """The host and port in a URL, or in an address with no scheme such as jaeger:4317."""
    parts = urlsplit(url if "://" in url else f"//{url}")
    return _plain(parts.hostname or ""), parts.port or _DEFAULT_PORTS.get(parts.scheme, 80)


def _plain(host: str) -> str:
    """The host as it is compared and recorded. httpx and urlsplit already lowercase it."""
    return host.strip("[]").rstrip(".")


def place_of(address: IPAddress) -> Place:
    plain = getattr(address, "ipv4_mapped", None) or address
    # 0.0.0.0 and :: reach this computer when they are connected to.
    if plain.is_loopback or plain.is_unspecified:
        return "this-computer"
    return "internet" if is_public_address(address) else "local-network"


def _admit(route: Route, host: str, port: int) -> list[IPAddress]:
    """The addresses that `host` may be reached at, IPv4 first. Raises Refused.

    Empty when the name can't be looked up.
    """
    host = _plain(host)
    if route.to is not None and (host, port) != route.to:
        # Before the lookup, which would send the name to a DNS server.
        allowed = f"{route.to[0]}:{route.to[1]}"
        _refuse(
            route,
            host,
            port,
            None,
            f"{host}:{port} isn't {allowed}, the only address allowed here.",
        )
    if not host:
        _refuse(route, host, port, None, "The address has no host name.")
    addresses = look_up(host) or []
    for address in addresses:
        named = host if host == str(address) else f"{host} ({address})"
        if route.only == "public" and not is_public_address(address):
            _refuse(
                route,
                host,
                port,
                address,
                f"{named} is a local or private network address. Web pages are only fetched "
                "from public addresses, so a page or a prompt can't use Quietpost to reach "
                "this computer or the local network.",
            )
        if route.only == "local" and is_public_address(address):
            _refuse(
                route,
                host,
                port,
                address,
                f"{named} is a public internet address. Quietpost only uses models on this "
                "computer or your local network.",
            )
        if route.only == "here" and place_of(address) != "this-computer":
            _refuse(
                route,
                host,
                port,
                address,
                f"{named} isn't this computer, so the connection to it has to be encrypted.",
            )
    return sorted(addresses, key=lambda address: address.version)


def _refuse(route: Route, host: str, port: int, address: IPAddress | None, why: str) -> NoReturn:
    place = place_of(address) if address else "unknown"
    shown = str(address) if address else ""
    try:
        ledger.current().record(Connection(host, port, shown, place, route.purpose, allowed=False))
    except (sqlite3.Error, OSError) as error:
        # It is refused all the same.
        logger.warning("refusal_not_recorded", host=host, port=port, error=str(error))
    raise Refused(why)


def _record(connection: Connection) -> None:
    """Add the entry that has to be there before the connection is made."""
    if connection.place == "this-computer":
        return
    try:
        ledger.current().record(connection)
    except (sqlite3.Error, OSError) as error:
        raise Refused(
            f"Quietpost didn't connect to {connection.host}, because it couldn't add the "
            f"connection to its record: {error}"
        ) from error


def _record_direct(route: Route, host: str, port: int, address: IPAddress) -> None:
    if route.recorded:
        _record(Connection(_plain(host), port, str(address), place_of(address), route.purpose))


def _record_proxied(route: Route, url: httpx.URL, proxy: tuple[str, int]) -> None:
    """Check a request that goes through a proxy, and record it.

    The proxy looks the name up again and connects by itself, so what the guard knows is
    the host that was asked for, and not which address was reached.
    """
    host, port = url.host, url.port or _DEFAULT_PORTS.get(url.scheme, 80)
    _admit(route, host, port)
    through = f"{proxy[0]}:{proxy[1]}"
    _record(Connection(_plain(host), port, "", "proxy", route.purpose, proxy=through))


# --- Where connections are made

# True while the guard connects, so that watch.py knows the connection.
connecting: ContextVar[bool] = ContextVar("connecting", default=False)


@contextmanager
def _connecting() -> Iterator[None]:
    token = connecting.set(True)
    try:
        yield
    finally:
        connecting.reset(token)


class _Time:
    """What is left of a timeout, shared out over the addresses still to try."""

    def __init__(self, timeout: float | None) -> None:
        self._end = None if timeout is None else time.monotonic() + timeout

    def share(self, tries: int = 1) -> float | None:
        # Never 0, which would mean "don't wait" to a socket.
        return None if self._end is None else max(self._end - time.monotonic(), 0.001) / tries


class _Backend(httpcore.NetworkBackend):
    """Makes the connections of a guarded httpx.Client."""

    def __init__(self, inner: httpcore.NetworkBackend, route: Route) -> None:
        self._inner = inner
        self._route = route

    def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: Iterable[Any] | None = None,
    ) -> httpcore.NetworkStream:
        left = _Time(timeout)
        addresses = _admit(self._route, host, port)
        failure: Exception = httpcore.ConnectError(f"{host} can't be looked up")
        options = None if socket_options is None else list(socket_options)
        for tried, address in enumerate(addresses):
            _record_direct(self._route, host, port, address)
            try:
                with _connecting():
                    return self._inner.connect_tcp(
                        str(address),
                        port,
                        left.share(len(addresses) - tried),
                        local_address,
                        options,
                    )
            except (httpcore.ConnectError, httpcore.ConnectTimeout) as error:
                failure = error
        raise failure

    def sleep(self, seconds: float) -> None:
        self._inner.sleep(seconds)


class _AsyncBackend(httpcore.AsyncNetworkBackend):
    """Makes the connections of a guarded httpx.AsyncClient.

    The lookup and the record wait for the network and the disk, so they run in a thread.
    """

    def __init__(self, inner: httpcore.AsyncNetworkBackend, route: Route) -> None:
        self._inner = inner
        self._route = route

    async def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: Iterable[Any] | None = None,
    ) -> httpcore.AsyncNetworkStream:
        left = _Time(timeout)
        try:
            async with asyncio.timeout(left.share()):
                addresses = await asyncio.to_thread(_admit, self._route, host, port)
        except TimeoutError as error:
            raise httpcore.ConnectTimeout(f"looking up {host} took too long") from error
        failure: Exception = httpcore.ConnectError(f"{host} can't be looked up")
        options = None if socket_options is None else list(socket_options)
        for tried, address in enumerate(addresses):
            await asyncio.to_thread(_record_direct, self._route, host, port, address)
            try:
                with _connecting():
                    return await self._inner.connect_tcp(
                        str(address),
                        port,
                        left.share(len(addresses) - tried),
                        local_address,
                        options,
                    )
            except (httpcore.ConnectError, httpcore.ConnectTimeout) as error:
                failure = error
        raise failure

    async def sleep(self, seconds: float) -> None:
        await self._inner.sleep(seconds)


class _ThroughProxy(httpx.BaseTransport):
    def __init__(self, inner: httpx.BaseTransport, route: Route, proxy: tuple[str, int]) -> None:
        self._inner = inner
        self._route = route
        self._proxy = proxy

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        try:
            _record_proxied(self._route, request.url, self._proxy)
        except Refused as refused:
            raise httpx.ConnectError(str(refused), request=request) from refused
        return self._inner.handle_request(request)

    def close(self) -> None:
        self._inner.close()


class _AsyncThroughProxy(httpx.AsyncBaseTransport):
    def __init__(
        self, inner: httpx.AsyncBaseTransport, route: Route, proxy: tuple[str, int]
    ) -> None:
        self._inner = inner
        self._route = route
        self._proxy = proxy

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        try:
            await asyncio.to_thread(_record_proxied, self._route, request.url, self._proxy)
        except Refused as refused:
            raise httpx.ConnectError(str(refused), request=request) from refused
        return await self._inner.handle_async_request(request)

    async def aclose(self) -> None:
        await self._inner.aclose()


# httpx has no public way to choose what makes its connections, so the guard sets a
# private attribute. When a new version has moved it, there is no client.
_CANT_GUARD = (
    "Quietpost can't check the connections of this version of httpx ({version}), so it makes "
    "none. Install the version that Quietpost was released with."
)


def _pool(transport: Any, kind: type[Any]) -> Any:
    pool = getattr(transport, "_pool", None)
    if not isinstance(pool, kind) or not hasattr(pool, "_network_backend"):
        raise RuntimeError(_CANT_GUARD.format(version=httpx.__version__))
    return pool


def _proxy_of(pool: Any) -> tuple[str, int] | None:
    url = getattr(pool, "_proxy_url", None)
    return (_plain(url.origin.host.decode()), url.origin.port) if url else None


def _guarded(transport: httpx.BaseTransport, route: Route) -> httpx.BaseTransport:
    if isinstance(transport, httpx.MockTransport):  # a test's, which connects to nothing
        return transport
    pool = _pool(transport, httpcore.ConnectionPool)
    proxy = _proxy_of(pool)
    direct = Route(route.purpose, to=proxy, recorded=False) if proxy else route
    pool._network_backend = _Backend(pool._network_backend, direct)
    return _ThroughProxy(transport, route, proxy) if proxy else transport


def _async_guarded(transport: httpx.AsyncBaseTransport, route: Route) -> httpx.AsyncBaseTransport:
    if isinstance(transport, httpx.MockTransport):
        return transport
    pool = _pool(transport, httpcore.AsyncConnectionPool)
    proxy = _proxy_of(pool)
    direct = Route(route.purpose, to=proxy, recorded=False) if proxy else route
    pool._network_backend = _AsyncBackend(pool._network_backend, direct)
    return _AsyncThroughProxy(transport, route, proxy) if proxy else transport
