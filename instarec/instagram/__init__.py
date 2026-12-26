from .client import InstagramClient
from .cookies import CookieClient
from .credentials import CredentialsClient
from .exceptions import *
from .lookup import UserInfo, resolve_user
from .session import Credentials, InstagramSession, load_credentials
from .watcher import Broadcast, LiveWatcher, WatcherState


def get_client(
    cookie_file: str | None = None,
    proxy: str | None = None,
    credentials_file: str | None = None,
) -> InstagramClient:
    if cookie_file:
        return CookieClient(cookie_file, proxy=proxy)
    return CredentialsClient(proxy=proxy, credentials_path=credentials_file)


__all__ = [
    "get_client",
    "resolve_user",
    "Broadcast",
    "Credentials",
    "InstagramClient",
    "InstagramSession",
    "LiveWatcher",
    "UserInfo",
    "WatcherState",
    "load_credentials",
    "AuthError",
    "InstagramError",
    "NetworkError",
    "UserNotFoundError",
    "UserNotLiveError",
]
