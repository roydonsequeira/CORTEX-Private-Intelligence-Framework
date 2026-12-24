"""Python with no network, for scripts/airplane_mode.py.

Python imports a module of this name when it starts, before anything else, so the process
under test and every process it starts run without a network. Each attempt to use one is
written to the file in AIRPLANE_LOG and refused.

An audit hook sees every internet socket that Python makes, whatever connects it
afterwards: asyncio on Windows connects without telling the hooks, but it needs a socket
first. A library that opens sockets in C isn't seen here. On Linux airplane_mode.py takes
the network away from the whole process too.
"""

import os
import socket
import sys
from typing import Any

_LOG = os.environ["AIRPLANE_LOG"]
_LOOKUPS = ("socket.getaddrinfo", "socket.gethostbyname", "socket.gethostbyaddr")


def _refuse_the_network(event: str, args: tuple[Any, ...]) -> None:
    internet = event == "socket.__new__" and args[1] in (socket.AF_INET, socket.AF_INET6)
    if internet or event in _LOOKUPS:
        with open(_LOG, "a", encoding="utf-8") as log:
            log.write(f"{event} {args[0] if event in _LOOKUPS else ''}\n")
        raise PermissionError(f"no network here: {event}")


with open(f"{_LOG}.processes", "a", encoding="utf-8") as started:
    started.write(f"{os.getpid()}\n")
sys.addaudithook(_refuse_the_network)
