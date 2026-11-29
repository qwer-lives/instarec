import asyncio

import pytest
from aiograpi import Client
from aiohttp_socks import ProxyType

from instarec.proxy import normalize_proxy_url, proxy_connector, redact_proxy_url


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("socks5h://proxy.example", "socks5h://proxy.example:1080"),
        ("socks5://proxy.example:1081", "socks5://proxy.example:1081"),
        ("SOCKS5H://u:p%40ss@proxy.example", "socks5h://u:p%40ss@proxy.example:1080"),
        ("http://proxy.example", "http://proxy.example:80"),
        ("https://proxy.example", "https://proxy.example:443"),
        ("proxy.example:3128", "http://proxy.example:3128"),
        ("socks5h://[::1]", "socks5h://[::1]:1080"),
        ("", None),
        (None, None),
    ],
)
def test_normalize_proxy_url(url, expected):
    assert normalize_proxy_url(url) == expected


@pytest.mark.parametrize(("url", "error"), [("ftp://proxy.example", "Unsupported"), ("socks5h://", "no host")])
def test_normalize_proxy_url_rejects(url, error):
    with pytest.raises(ValueError, match=error):
        normalize_proxy_url(url)


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("socks5h://user:p@ss@proxy.example:1080", "socks5h://***@proxy.example:1080"),
        ("user:pass@proxy.example:3128", "***@proxy.example:3128"),
        ("socks5://proxy.example:1080", "socks5://proxy.example:1080"),
        (None, None),
    ],
)
def test_redact_proxy_url(url, expected):
    assert redact_proxy_url(url) == expected


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("socks5h://proxy.example", (ProxyType.SOCKS5, "proxy.example", 1080, True, None, None)),
        ("socks5://u:p%40ss@proxy.example:1081", (ProxyType.SOCKS5, "proxy.example", 1081, False, "u", "p@ss")),
        ("socks4a://proxy.example", (ProxyType.SOCKS4, "proxy.example", 1080, True, None, None)),
        ("proxy.example:3128", (ProxyType.HTTP, "proxy.example", 3128, None, None, None)),
    ],
)
def test_proxy_connector(url, expected):
    async def build():
        connector = proxy_connector(url)
        try:
            return (
                connector._proxy_type,
                connector._proxy_host,
                connector._proxy_port,
                connector._rdns,
                connector._proxy_username,
                connector._proxy_password,
            )
        finally:
            await connector.close()

    assert asyncio.run(build()) == expected


def test_aiograpi_client_accepts_socks_proxy():
    client = Client(proxy=normalize_proxy_url("socks5h://proxy.example"))
    assert client.proxy == "socks5h://proxy.example:1080"
