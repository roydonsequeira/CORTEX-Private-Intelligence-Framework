"""An internet made of servers on this computer, and an independent list of what connects.

Names and addresses are made up here, and a connection to one of the addresses lands on a
server that the test runs. The interception is below everything that Quietpost does: it
replaces the calls that open a socket, so it sees connections that the guard doesn't.
Nothing leaves this computer: a connection to an address nobody listens on is refused.
"""

import asyncio
import ipaddress
import socket
import sys
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import httpx
import pytest

Answer = list[str] | Callable[[], list[str]]


class Site:
    """An HTTP server on this computer that keeps the requests it gets."""

    def __init__(self, answer: Callable[[httpx.Request], httpx.Response]) -> None:
        self.requests: list[str] = []
        self.hosts: list[str] = []
        site = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                site.requests.append(self.path)
                site.hosts.append(self.headers.get("Host", ""))
                sent = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                # A request through a proxy names the whole URL.
                url = self.path if "://" in self.path else f"http://{site.hosts[-1]}{self.path}"
                response = answer(httpx.Request(self.command, url, content=sent))
                self.send_response(response.status_code)
                for name, value in response.headers.items():
                    self.send_header(name, value)
                self.end_headers()
                self.wfile.write(response.content)

            do_POST = do_GET

            def log_message(self, *args: Any) -> None:
                pass

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self._server.server_port
        threading.Thread(target=self._server.serve_forever, args=(0.02,), daemon=True).start()

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()


class FakeInternet:
    def __init__(self) -> None:
        self.names: dict[str, Answer] = {}
        self.looked_up: list[str] = []
        # Every TCP connection to somewhere other than this computer, as it was opened.
        self.connected: list[tuple[str, int]] = []
        self._sites: dict[tuple[str, int], int] = {}

    def host(self, address: str, port: int, site: "Site | int") -> None:
        """Connections to this address reach `site`, or this port of this computer."""
        self._sites[(address, port)] = site if isinstance(site, int) else site.port

    def _lands_on(self, conn: socket.socket, address: Any) -> Any:
        if conn.type != socket.SOCK_STREAM or conn.family not in (socket.AF_INET, socket.AF_INET6):
            return address
        host, port = str(address[0]), int(address[1])
        try:
            here = ipaddress.ip_address(host).is_loopback
        except ValueError:  # connect() was given a name
            host, here = self._resolve(host)[0], False
        if here:
            return address
        self.connected.append((host, port))
        if (host, port) not in self._sites:
            raise ConnectionRefusedError(10061, "nobody listens there in the fake internet")
        return ("127.0.0.1", self._sites[(host, port)])

    def _resolve(self, name: str) -> list[str]:
        self.looked_up.append(name)
        answer = self.names.get(name)
        if answer is None:
            raise socket.gaierror(11001, "no such name in the fake internet")
        return answer() if callable(answer) else answer

    def install(self, monkeypatch: pytest.MonkeyPatch) -> None:
        real_getaddrinfo = socket.getaddrinfo
        real_connect, real_connect_ex = socket.socket.connect, socket.socket.connect_ex

        def announced(conn: socket.socket, address: Any) -> Any:
            # Python tells its audit hooks where a socket connects. The call below goes to
            # this computer, so they have to hear the address that was meant from here.
            sys.audit("socket.connect", conn, address)
            return self._lands_on(conn, address)

        def getaddrinfo(host: Any, port: Any, *args: Any, **kwargs: Any) -> Any:
            name = host.decode() if isinstance(host, bytes) else host
            try:
                ipaddress.ip_address(name or "127.0.0.1")
            except ValueError:
                if name == "localhost":
                    return real_getaddrinfo(host, port, *args, **kwargs)
                # Python itself encodes other letters by the rules of 2003, and httpx by newer
                # ones: two names for one host.
                if isinstance(name, str) and not name.isascii():
                    name = name.encode("idna").decode()
                found = [
                    real_getaddrinfo(address, port, *args, **kwargs)
                    for address in self._resolve(str(name))
                ]
                return [info for infos in found for info in infos]
            return real_getaddrinfo(host, port, *args, **kwargs)

        monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)
        monkeypatch.setattr(socket.socket, "connect", lambda s, a: real_connect(s, announced(s, a)))
        monkeypatch.setattr(
            socket.socket, "connect_ex", lambda s, a: real_connect_ex(s, announced(s, a))
        )
        if sys.platform == "win32":
            from asyncio.windows_events import IocpProactor

            real_overlapped = IocpProactor.connect

            def connect(proactor: Any, conn: socket.socket, address: Any) -> asyncio.Future[Any]:
                return real_overlapped(proactor, conn, self._lands_on(conn, address))

            monkeypatch.setattr(IocpProactor, "connect", connect)


@contextmanager
def site(
    body: str = "hello",
    redirect: str = "",
    answer: Callable[[httpx.Request], httpx.Response] | None = None,
) -> Iterator[Site]:
    """A site with one text, or one that sends every page on, or one that `answer` runs."""

    def page(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(404, text="")
        if redirect:
            return httpx.Response(302, headers={"location": redirect})
        return httpx.Response(200, text=body)

    server = Site(answer or page)
    try:
        yield server
    finally:
        server.close()
