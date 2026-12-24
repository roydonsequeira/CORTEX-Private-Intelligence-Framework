"""Notices connections that leave this computer without the guard.

`quietpost serve` runs this. A plugin, or a library that Quietpost uses, can open a
connection of its own; it is recorded as "other" and not stopped, because a plugin is the
owner's choice.

Python announces a socket's connect to audit hooks. On Windows, asyncio connects in
another way that isn't announced, so that call is wrapped. Three things can't be seen from
here: sockets that a library opens in C (gRPC does, see `guard.announce`), UDP, and other
programs. uvloop is such a library, so the server runs on asyncio's own event loop.
"""

from __future__ import annotations

import asyncio
import ipaddress
import sqlite3
import sys
import threading
from collections.abc import Callable
from queue import SimpleQueue
from socket import AF_INET, AF_INET6, SOCK_STREAM, socket
from typing import Any

import structlog

from quietpost.network import look_up
from quietpost.trust import ledger
from quietpost.trust.guard import connecting, place_of
from quietpost.trust.ledger import Connection

logger = structlog.get_logger(__name__)

# Where the seen connections wait for the thread that records them, or None while nothing
# watches. A connection is never held up for its entry: it isn't Quietpost's own.
_seen: SimpleQueue[tuple[str, int] | None] | None = None
_writer: threading.Thread | None = None
_hooked = False
_undo: Callable[[], None] | None = None


def start() -> None:
    """Record, from now on, the connections that the guard didn't make."""
    global _seen, _writer, _hooked, _undo
    if _seen is not None:
        return
    _seen = SimpleQueue()
    _writer = threading.Thread(target=_write, args=(_seen,), name="connections", daemon=True)
    _writer.start()
    if not _hooked:
        # A hook can't be taken out again, so there is one per process.
        sys.addaudithook(_hook)
        _hooked = True
    _undo = _wrap_asyncio()
    loop = _running_loop()
    if loop is not None and not type(loop).__module__.startswith("asyncio"):
        logger.warning(
            "connections_not_all_seen",
            event_loop=type(loop).__module__,
            fix="Start the server with uvicorn's --loop asyncio, as `quietpost serve` does.",
        )


def stop() -> None:
    """Stop watching, once what was seen is recorded."""
    global _seen, _writer, _undo
    if _seen is None or _writer is None:
        return
    seen, writer = _seen, _writer
    _seen = _writer = None
    if _undo is not None:
        _undo()
        _undo = None
    seen.put(None)
    writer.join(timeout=10)


def _running_loop() -> asyncio.AbstractEventLoop | None:
    try:
        return asyncio.get_running_loop()
    except RuntimeError:
        return None


def _hook(event: str, args: tuple[Any, ...]) -> None:
    if event == "socket.connect":
        _notice(*args)


def _wrap_asyncio() -> Callable[[], None] | None:
    """Notice the connections of asyncio on Windows. Returns what takes that back."""
    if sys.platform == "win32":
        from asyncio.windows_events import IocpProactor

        original = IocpProactor.connect

        def connect(self: IocpProactor, conn: socket, address: Any) -> Any:
            _notice(conn, address)
            return original(self, conn, address)

        def undo() -> None:
            IocpProactor.connect = original  # type: ignore[method-assign]

        IocpProactor.connect = connect  # type: ignore[method-assign]
        return undo
    return None


def _notice(conn: socket, address: Any) -> None:
    """Queue a TCP connection. Never raises: an audit hook that does stops the connection."""
    seen = _seen
    if seen is None or connecting.get():
        return
    try:
        if conn.type == SOCK_STREAM and conn.family in (AF_INET, AF_INET6):
            seen.put((str(address[0]), int(address[1])))
    except Exception as error:  # a socket-like object of some library
        logger.warning("connection_not_recorded", error=str(error))


def _write(seen: SimpleQueue[tuple[str, int] | None]) -> None:
    while (item := seen.get()) is not None:
        try:
            _record(*item)
        except (sqlite3.Error, OSError) as error:
            logger.warning("connection_not_recorded", host=item[0], port=item[1], error=str(error))


def _record(host: str, port: int) -> None:
    addresses = look_up(host)
    if not addresses:
        return  # nothing left: the name leads nowhere
    place = place_of(addresses[0])
    if place != "this-computer":
        # When a name was given, the socket looked it up by itself, so which of its
        # addresses it reached isn't known.
        address = host if _is_address(host) else ""
        ledger.current().record(Connection(host, port, address, place, "other"))


def _is_address(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return False
    return True
