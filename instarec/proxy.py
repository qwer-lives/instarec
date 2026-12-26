import asyncio
from urllib.parse import SplitResult, unquote, urlsplit

import aiohttp
from aiohttp_socks import ProxyConnectionError, ProxyConnector, ProxyError, ProxyTimeoutError, ProxyType

# aiohttp_socks' errors derive from Exception, not from aiohttp.ClientError or TimeoutError; a SOCKS proxy that closes
# the connection during the handshake raises IncompleteReadError
NETWORK_ERRORS = (
    TimeoutError,
    aiohttp.ClientError,
    asyncio.IncompleteReadError,
    ProxyError,
    ProxyConnectionError,
    ProxyTimeoutError,
)
DEFAULT_PORTS = {"http": 80, "https": 443, "socks4": 1080, "socks4a": 1080, "socks5": 1080, "socks5h": 1080}
CONNECTOR_SCHEMES = {
    "http": (ProxyType.HTTP, None),
    "socks4": (ProxyType.SOCKS4, False),
    "socks4a": (ProxyType.SOCKS4, True),
    "socks5": (ProxyType.SOCKS5, False),
    "socks5h": (ProxyType.SOCKS5, True),
}


def normalize_proxy_url(url: str | None) -> str | None:
    if not url:
        return None
    if "://" not in url:
        url = f"http://{url}"
    scheme, _, rest = url.partition("://")
    scheme = scheme.lower()
    if scheme not in DEFAULT_PORTS:
        raise ValueError(f"Unsupported proxy scheme: {scheme} (supported: {', '.join(DEFAULT_PORTS)})")
    parts = urlsplit(f"{scheme}://{rest}")
    if not parts.hostname:
        raise ValueError(f"Proxy URL has no host: {redact_proxy_url(url)}")
    if parts.port is None:
        rest = f"{parts.netloc}:{DEFAULT_PORTS[scheme]}{rest[len(parts.netloc) :]}"
    return f"{scheme}://{rest}"


def redact_proxy_url(url: str | None) -> str | None:
    if not url:
        return url
    scheme, sep, rest = url.partition("://")
    if not sep:
        scheme, rest = "", url
    _, at, host = rest.rpartition("@")
    return f"{scheme}{sep}***@{host}" if at else url


def split_download_proxy(url: str) -> SplitResult:
    parts = urlsplit(normalize_proxy_url(url))
    if parts.scheme not in CONNECTOR_SCHEMES:
        raise ValueError(f"Unsupported proxy scheme for downloads: {parts.scheme}")
    return parts


def proxy_connector(url: str) -> ProxyConnector:
    parts = split_download_proxy(url)
    proxy_type, rdns = CONNECTOR_SCHEMES[parts.scheme]
    return ProxyConnector(
        proxy_type=proxy_type,
        host=parts.hostname,
        port=parts.port,
        username=unquote(parts.username) if parts.username else None,
        password=unquote(parts.password) if parts.password else None,
        rdns=rdns,
    )
