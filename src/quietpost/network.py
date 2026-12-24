"""Where a host name points: shared by the guard on outbound connections and the
model server check. And how HTTPS connections are verified."""

import asyncio
import ipaddress
import socket
import ssl
from typing import Any

IPAddress = ipaddress.IPv4Address | ipaddress.IPv6Address


def look_up(host: str) -> list[IPAddress] | None:
    """The IP addresses ``host`` resolves to, or None if it does not resolve.

    An IP literal (with or without IPv6 brackets) is returned as is.
    """
    host = host.strip("[]")
    if not host:
        return None
    try:
        return [ipaddress.ip_address(host)]
    except ValueError:
        pass
    try:
        infos = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    except (socket.gaierror, UnicodeError):
        return None
    return list(dict.fromkeys(_address(info[4]) for info in infos))


async def resolve_addresses(host: str) -> list[IPAddress] | None:
    """`look_up` without holding up the event loop."""
    return await asyncio.to_thread(look_up, host)


def _address(sockaddr: tuple[Any, ...]) -> IPAddress:
    """The address in what getaddrinfo returns.

    A link-local IPv6 address only works with its zone, which Linux gives as a number
    apart from the address.
    """
    text = str(sockaddr[0])
    if len(sockaddr) == 4 and sockaddr[3] and "%" not in text:
        text = f"{text}%{sockaddr[3]}"
    return ipaddress.ip_address(text)


def is_public_address(address: IPAddress) -> bool:
    """True for a globally routable address (an IPv4-mapped IPv6 is judged as IPv4).

    Loopback, private networks, link-local (cloud metadata), carrier-grade NAT
    (Tailscale's 100.64.0.0/10) and reserved ranges are not public.
    """
    mapped = getattr(address, "ipv4_mapped", None)
    return (mapped or address).is_global


def ssl_context() -> ssl.SSLContext | bool:
    """Verify TLS against the operating system trust store when available.

    Corporate proxies and antivirus products that inspect HTTPS install their
    root certificate in the OS store, not in certifi's bundle, so plain certifi
    verification fails on those machines. ``truststore`` delegates to the OS.
    """
    try:
        import truststore

        return truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    except Exception:  # optional dependency or unsupported platform
        return True
