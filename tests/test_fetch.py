import asyncio

import httpx
import pytest

from webdata import fetch
from webdata.fetch import FetchError, check_ip

PUBLIC_IP = "93.184.215.14"


@pytest.mark.parametrize(
    "ip",
    [
        "127.0.0.1", "10.1.2.3", "172.16.0.5", "192.168.1.1", "169.254.169.254", "100.64.0.1", "0.0.0.0",
        "224.0.0.1", "::1", "fe80::1%en0", "fd00::1", "::ffff:127.0.0.1", "::ffff:10.0.0.1", "not-an-ip",
    ],
)
def test_private_and_special_addresses_are_blocked(ip):
    with pytest.raises(FetchError, match="Blocked"):
        check_ip(ip)


@pytest.mark.parametrize("ip", [PUBLIC_IP, "8.8.8.8", "2606:4700:4700::1111"])
def test_public_addresses_are_allowed(ip):
    check_ip(ip)


@pytest.fixture
def fake_dns(monkeypatch):
    """Resolve test host names without real DNS."""
    table = {"public.test": [PUBLIC_IP], "internal.test": ["10.0.0.7"], "mixed.test": [PUBLIC_IP, "127.0.0.1"]}

    async def resolve(host, port):
        if host not in table:
            raise FetchError(f"Could not resolve {host}.")
        return table[host]

    monkeypatch.setattr(fetch, "resolve", resolve)
    return table


def run(coro):
    return asyncio.run(coro)


@pytest.mark.parametrize(
    ("url", "message"),
    [
        ("file:///etc/hosts", "Only http and https"),
        ("ftp://public.test/", "Only http and https"),
        ("http://user:secret@public.test/", "credentials"),
        ("http:///nohost", "no host"),
        ("http://public.test:99999/", "invalid port"),
        ("http://internal.test/", "Blocked"),
        ("http://mixed.test/", "Blocked"),
        ("http://unknown.test/", "Could not resolve"),
    ],
)
def test_check_url_rejects_unsafe_urls(fake_dns, url, message):
    with pytest.raises(FetchError, match=message):
        run(fetch.check_url(url))


def transport(routes):
    def handler(request: httpx.Request) -> httpx.Response:
        return routes[str(request.url)]()

    return httpx.MockTransport(handler)


def test_fetch_returns_text_and_follows_safe_redirects(fake_dns):
    routes = {
        "http://public.test/old": lambda: httpx.Response(301, headers={"location": "/new"}),
        "http://public.test/new": lambda: httpx.Response(
            200, headers={"content-type": "text/html; charset=utf-8"}, text="<title>Hi</title>"),
    }
    page = run(fetch.fetch("http://public.test/old", transport=transport(routes)))
    assert page.url == "http://public.test/new"
    assert page.status == 200 and page.text == "<title>Hi</title>" and not page.truncated


def test_fetch_checks_every_redirect_hop(fake_dns):
    routes = {"http://public.test/go": lambda: httpx.Response(302, headers={"location": "http://internal.test/"})}
    with pytest.raises(FetchError, match="Blocked"):
        run(fetch.fetch("http://public.test/go", transport=transport(routes)))


def test_fetch_stops_redirect_loops(fake_dns):
    routes = {"http://public.test/loop": lambda: httpx.Response(302, headers={"location": "/loop"})}
    with pytest.raises(FetchError, match="Too many redirects"):
        run(fetch.fetch("http://public.test/loop", transport=transport(routes)))


def test_fetch_rejects_binary_content(fake_dns):
    routes = {"http://public.test/file": lambda: httpx.Response(
        200, headers={"content-type": "application/pdf"}, content=b"%PDF")}
    with pytest.raises(FetchError, match="Unsupported content type"):
        run(fetch.fetch("http://public.test/file", transport=transport(routes)))


def test_fetch_truncates_large_pages(fake_dns, monkeypatch):
    monkeypatch.setattr(fetch, "MAX_BYTES", 10)
    routes = {"http://public.test/big": lambda: httpx.Response(
        200, headers={"content-type": "text/plain"}, content=b"x" * 50)}
    page = run(fetch.fetch("http://public.test/big", transport=transport(routes)))
    assert page.text == "x" * 10 and page.truncated


def test_fetch_checks_the_connected_peer(fake_dns):
    class Stream:
        def get_extra_info(self, name):
            return ("10.0.0.9", 80) if name == "server_addr" else None

    routes = {"http://public.test/rebind": lambda: httpx.Response(
        200, headers={"content-type": "text/html"}, text="secret", extensions={"network_stream": Stream()})}
    with pytest.raises(FetchError, match="Blocked"):
        run(fetch.fetch("http://public.test/rebind", transport=transport(routes)))
