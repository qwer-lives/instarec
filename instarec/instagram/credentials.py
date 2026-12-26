import asyncio
import re
from pathlib import Path
from typing import Any

from aiograpi.exceptions import ClientNotFoundError, UserNotFound
from platformdirs import user_config_path

from .. import log
from .client import InstagramClient
from .exceptions import InstagramError, UserNotFoundError
from .session import InstagramSession, load_credentials

CONFIG_DIR = user_config_path("instarec", "instarec")


def session_path(username: str, credentials_path: Path) -> Path:
    name = re.sub(r"[^\w.@+-]", "_", username.lower())
    path = CONFIG_DIR / f"session_{name}.json"
    # Up to 2.3.0 all accounts shared session.json
    shared_path, default_path = CONFIG_DIR / "session.json", CONFIG_DIR / "credentials.json"
    is_owner = credentials_path == default_path or not default_path.exists()
    if is_owner and shared_path.exists() and not path.exists():
        log.API.info(f"Using the session in {shared_path} for {username}. It is now {path.name}.")
        shared_path.rename(path)
    return path


def load_session(credentials_path: str | Path | None, proxy: str | None) -> InstagramSession:
    path = Path(credentials_path) if credentials_path else CONFIG_DIR / "credentials.json"
    credentials = load_credentials(path)
    return InstagramSession(credentials, session_path(credentials.username, path), proxy)


class CredentialsClient(InstagramClient):
    def __init__(self, proxy: str | None = None, credentials_path: str | Path | None = None):
        super().__init__(proxy)
        self.credentials_path = credentials_path
        self.session: InstagramSession | None = None

    async def __aenter__(self):
        if self.session is None:
            self.session = await asyncio.to_thread(load_session, self.credentials_path, self.proxy)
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
            raise InstagramError(f"Instagram API error: {e}") from e

    async def fetch_live_info(self, user_id: str) -> dict[str, Any]:
        return await self._private_request(
            "live/web_info/", {"target_user_id": user_id}, f"User '{user_id}' not found or not currently live"
        )

    async def fetch_story_feed_info(self, user_id: str) -> dict[str, Any]:
        return await self._private_request(
            f"feed/user/{user_id}/story/", None, f"Story feed for '{user_id}' not available"
        )
