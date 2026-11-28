from abc import ABC, abstractmethod
from typing import Any

from .. import log
from .exceptions import UserNotFoundError, UserNotLiveError
from .lookup import BASE_HEADERS, fetch_url, normalize_identifier, resolve_user

LIVE_API_URL = "https://www.instagram.com/api/v1/live/web_info/?target_user_id={user_id}"
STORY_FEED_API_URL = "https://www.instagram.com/api/v1/feed/user/{user_id}/story/"


class InstagramClient(ABC):
    def __init__(self, proxy: str | None = None):
        self.proxy = proxy
        self.headers: dict[str, str] = {}
        self.cookies: dict[str, str] = {}

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        return False

    def get_headers(self) -> dict[str, str]:
        headers = dict(BASE_HEADERS)
        headers.update(self.headers)
        return headers

    def get_cookies(self) -> dict[str, str]:
        return dict(self.cookies)

    async def _fetch_url(self, url: str, headers: dict | None = None) -> tuple[int, str, str]:
        req_headers = self.get_headers()
        if headers:
            req_headers.update(headers)
        return await fetch_url(url, req_headers, self.get_cookies(), self.proxy)

    async def fetch_user_id(self, username: str) -> str:
        user = await resolve_user(username, headers=self.get_headers(), cookies=self.get_cookies(), proxy=self.proxy)
        return user.user_id

    @abstractmethod
    async def fetch_live_info(self, user_id: str) -> dict[str, Any]:
        pass

    @abstractmethod
    async def fetch_story_feed_info(self, user_id: str) -> dict[str, Any]:
        pass

    async def user_id_of(self, identifier: str) -> str:
        """The numeric user ID of a username, `@username`, profile URL or user ID."""
        clean_id = normalize_identifier(identifier)
        if clean_id.isdigit():
            return clean_id
        log.API.debug(f"Resolving user ID for username: '{clean_id}'")
        return await self.fetch_user_id(clean_id)

    async def get_mpd(self, identifier: str) -> str:
        user_id = await self.user_id_of(identifier)

        log.API.info(f"Checking live status for {user_id}...")
        try:
            live_info = await self.fetch_live_info(user_id)
            if mpd_url := live_info.get("dash_abr_playback_url"):
                log.API.info(f"Found MPD for {user_id}: {mpd_url}")
                return mpd_url
        except UserNotFoundError:
            log.API.info("User doesn't seem to be live")

        log.API.info("Checking their story feed in case they are a co-host...")
        story_feed_info = await self.fetch_story_feed_info(user_id)
        if (broadcast := story_feed_info.get("broadcast")) and (mpd_url := broadcast.get("dash_abr_playback_url")):
            host = broadcast.get("broadcast_owner", {})
            host_username = host.get("username", user_id)
            log.API.info(f"Found broadcast via story feed (host: {host_username}): {mpd_url}")
            return mpd_url

        raise UserNotLiveError(f"{identifier} is not currently live.")
