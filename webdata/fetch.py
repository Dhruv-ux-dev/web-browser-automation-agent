"""Fetch public web pages without letting a prompt reach private networks.

The agent is driven by untrusted prompts, so every request is checked before it is sent and again after the
connection is made: only http(s) URLs whose host resolves to public internet addresses are fetched, redirects are
followed by hand so each hop is checked, and the peer address of the actual connection is verified so a DNS answer
that changes between the check and the connection (DNS rebinding) cannot reach an internal service.
"""

from __future__ import annotations

import asyncio
import ipaddress
import socket
from dataclasses import dataclass
from urllib.parse import urljoin, urlsplit

import httpx

MAX_BYTES = 2_000_000
MAX_REDIRECTS = 5
TIMEOUT = httpx.Timeout(15.0, connect=10.0)
TEXT_TYPES = ("text/html", "application/xhtml+xml", "text/plain")
HEADERS = {
    "User-Agent": "Mozilla/5.0 (compatible; WebDataMCP/1.0)",
    "Accept": "text/html,application/xhtml+xml,text/plain;q=0.9,*/*;q=0.1",
}


class FetchError(Exception):
    """The page could not be fetched. The message is safe to show to the model."""


@dataclass
class Page:
    url: str
    status: int
    content_type: str
    text: str
    truncated: bool


def check_ip(ip: str) -> None:
    """Raise FetchError unless ip is a public internet address."""
    try:
        addr = ipaddress.ip_address(ip.split("%", 1)[0])
    except ValueError as err:
        raise FetchError(f"Blocked: {ip!r} is not a valid address.") from err
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped:
        addr = addr.ipv4_mapped
    if not addr.is_global or addr.is_multicast:
        raise FetchError(f"Blocked: {addr} is not a public internet address.")


async def resolve(host: str, port: int) -> list[str]:
    """Return every address the host resolves to. Tests replace this to avoid real DNS."""
    try:
        infos = await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror as err:
        raise FetchError(f"Could not resolve {host}.") from err
    return [info[4][0] for info in infos]


async def check_url(url: str) -> None:
    """Raise FetchError unless url is an http(s) URL whose host resolves only to public addresses."""
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https"):
        raise FetchError("Only http and https URLs are allowed.")
    if not parts.hostname:
        raise FetchError("The URL has no host name.")
    if parts.username or parts.password:
        raise FetchError("URLs with credentials are not allowed.")
    try:
        port = parts.port or (443 if parts.scheme == "https" else 80)
    except ValueError as err:
        raise FetchError("The URL has an invalid port.") from err
    addresses = await resolve(parts.hostname, port)
    if not addresses:
        raise FetchError(f"Could not resolve {parts.hostname}.")
    for address in addresses:
        check_ip(address)


def check_peer(response: httpx.Response) -> None:
    """Verify the address the connection actually went to (guards against DNS rebinding)."""
    stream = response.extensions.get("network_stream")
    if stream is None:
        return
    peer = stream.get_extra_info("server_addr")
    if peer:
        check_ip(str(peer[0]))


async def fetch(url: str, transport: httpx.AsyncBaseTransport | None = None) -> Page:
    """Fetch a text or HTML page, following up to MAX_REDIRECTS checked redirects."""
    async with httpx.AsyncClient(
        timeout=TIMEOUT, follow_redirects=False, trust_env=False, headers=HEADERS, transport=transport
    ) as client:
        for _ in range(MAX_REDIRECTS + 1):
            await check_url(url)
            try:
                async with client.stream("GET", url) as response:
                    check_peer(response)
                    if response.is_redirect:
                        location = response.headers.get("location")
                        if not location:
                            raise FetchError("The server sent a redirect without a location.")
                        url = urljoin(str(response.url), location)
                        continue
                    content_type = response.headers.get("content-type", "").split(";")[0].strip().lower()
                    if content_type and not content_type.startswith(TEXT_TYPES):
                        raise FetchError(f"Unsupported content type {content_type!r}; only HTML and text pages.")
                    body = bytearray()
                    truncated = False
                    async for chunk in response.aiter_bytes():
                        body += chunk
                        if len(body) > MAX_BYTES:
                            truncated = True
                            break
                    text = bytes(body[:MAX_BYTES]).decode(response.encoding or "utf-8", errors="replace")
                    return Page(str(response.url), response.status_code, content_type, text, truncated)
            except httpx.HTTPError as err:
                raise FetchError(f"Request failed ({type(err).__name__}).") from err
        raise FetchError("Too many redirects.")
