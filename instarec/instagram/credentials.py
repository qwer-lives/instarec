import asyncio
from pathlib import Path
from typing import Any

from aiograpi.exceptions import ClientNotFoundError, UserNotFound
from platformdirs import user_config_path

from .client import InstagramClient
from .exceptions import AuthError, InstagramError, UserNotFoundError
from .session import InstagramSession, load_credentials


class CredentialsClient(InstagramClient):
    def __init__(self, proxy: str | None = None, credentials_path: str | Path | None = None):
        super().__init__(proxy)
        config_dir = user_config_path("instarec", "instarec")
        self.credentials_path = Path(credentials_path) if credentials_path else (config_dir / "credentials.json")
        self.session_path = config_dir / "session.json"
        self.session: InstagramSession | None = None

    async def __aenter__(self):
        if self.session is None:
            credentials = await asyncio.to_thread(load_credentials, self.credentials_path)
            self.session = InstagramSession(credentials, self.session_path, self.proxy)
            await self.session.get_client()
        return self

    def get_cookies(self) -> dict[str, str]:
        return self.session.cookies() if self.session else super().get_cookies()

    async def _private_request(self, endpoint: str, params: dict[str, str] | None, not_found_msg: str) -> dict:
        try:
            return await self.session.private_request(endpoint, params=params)
        except (ClientNotFoundError, UserNotFound) as e:
            raise UserNotFoundError(not_found_msg) from e
        except InstagramError:
            raise
        except Exception as e:
            raise AuthError(f"Instagram API error: {e}") from e

    async def fetch_live_info(self, user_id: str) -> dict[str, Any]:
        return await self._private_request(
            "live/web_info/", {"target_user_id": user_id}, f"User '{user_id}' not found or not currently live"
        )

    async def fetch_story_feed_info(self, user_id: str) -> dict[str, Any]:
        return await self._private_request(
            f"feed/user/{user_id}/story/", None, f"Story feed for '{user_id}' not available"
        )
