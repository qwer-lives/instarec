import asyncio
import contextlib
import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TypeVar

from aiograpi import Client
from aiograpi.exceptions import ChallengeRequired, ClientLoginRequired, LoginRequired, TwoFactorRequired

from .. import log
from ..proxy import normalize_proxy_url
from .exceptions import AuthError

T = TypeVar("T")

DEVICE_SETTINGS_KEYS = (
    "uuids",
    "device_settings",
    "user_agent",
    "country",
    "country_code",
    "locale",
    "timezone_offset",
)


def is_login_required(error: Exception) -> bool:
    return isinstance(error, (LoginRequired, ClientLoginRequired)) or "login_required" in str(error).lower()


@dataclass(frozen=True)
class Credentials:
    username: str
    password: str
    totp_seed: str | None = None


def load_credentials(path: Path) -> Credentials:
    if not path.exists():
        log.API.critical(f"Credentials file not found at: {path}")
        raise FileNotFoundError(
            f"Credentials file not found at: {path}\n"
            "Please create a 'credentials.json' file with 'username', 'password', and optional 'totp_seed'."
        )
    try:
        with path.open("r", encoding="utf-8") as f:
            creds = json.load(f)
        username = str(creds["username"]).strip()
        password = str(creds["password"])
    except (json.JSONDecodeError, KeyError) as e:
        log.API.critical(f"Error reading credentials file: {e}")
        raise AuthError(f"Invalid credentials file: {e}") from e

    raw_totp = creds.get("totp_seed") or creds.get("totp") or creds.get("2fa_seed")
    return Credentials(username, password, "".join(str(raw_totp).split()) if raw_totp else None)


class InstagramSession:
    """A logged-in aiograpi client, cached in a session file that keeps the device identity across re-logins."""

    def __init__(self, credentials: Credentials, session_path: str | Path, proxy: str | None = None):
        self.credentials = credentials
        self.session_path = Path(session_path)
        self.proxy = normalize_proxy_url(proxy)
        self.client: Client | None = None
        self.last_error: str | None = None
        self.challenge = False
        self._lock = asyncio.Lock()

    @staticmethod
    def clear_auth(session_path: str | Path) -> None:
        """Drop the login from a session file but keep the device identity (UUIDs, device settings)."""
        path = Path(session_path)
        if not path.exists():
            return
        try:
            settings = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:
            log.API.warning(f"Could not read session file {path}: {e}")
            settings = None
        if isinstance(settings, dict) and settings.get("uuids"):
            device = {key: settings[key] for key in DEVICE_SETTINGS_KEYS if key in settings}
            path.write_text(json.dumps(device, indent=4), encoding="utf-8")
            log.API.debug("Cleared the session login, keeping the device identity.")
            return
        with contextlib.suppress(OSError):
            path.unlink()
            log.API.debug(f"Deleted session file {path}.")

    async def get_client(self) -> Client:
        async with self._lock:
            if self.client is None:
                self.client = await self._login()
            return self.client

    async def request(self, call: Callable[[Client], Awaitable[T]]) -> T:
        """`await call(client)`, logging in again once if the session turns out to be expired."""
        client = await self.get_client()
        try:
            return await call(client)
        except Exception as e:
            if not is_login_required(e):
                raise
            log.API.warning("Session expired or invalid, logging in again...")
            await self.invalidate(client)
            client = await self.get_client()
            return await call(client)

    async def private_request(self, endpoint: str, **kwargs: Any) -> dict[str, Any]:
        return await self.request(lambda client: client.private_request(endpoint, **kwargs))

    async def invalidate(self, client: Client | None = None) -> None:
        """Forget the login (keeping the device identity) so the next request logs in again."""
        async with self._lock:
            if client is not None and client is not self.client:
                return
            self.client = None
            await asyncio.to_thread(self.clear_auth, self.session_path)

    async def save(self) -> None:
        if self.client is not None:
            await asyncio.to_thread(self._save_settings, self.client)

    def cookies(self) -> dict[str, str]:
        return self.client.cookie_dict if self.client is not None else {}

    def _load_settings(self, client: Client) -> None:
        if not self.session_path.exists():
            log.API.debug(f"Cached session not found at {self.session_path}, logging in.")
            return
        try:
            client.load_settings(self.session_path, override_app_version=True)
            log.API.debug(f"Loaded cached session from {self.session_path}")
        except Exception as e:
            log.API.warning(f"Failed to load session file: {e}, logging in again.")
            with contextlib.suppress(OSError):
                self.session_path.unlink()

    def _save_settings(self, client: Client) -> None:
        try:
            self.session_path.parent.mkdir(parents=True, exist_ok=True)
            client.dump_settings(self.session_path)
        except OSError as e:
            log.API.warning(f"Failed to save session file: {e}")

    async def _login(self) -> Client:
        client = Client(proxy=self.proxy, delay_range=[1, 2])
        await asyncio.to_thread(self._load_settings, client)
        client.set_retry_config(private_transport="curl")
        had_session = bool(client.user_id)

        username, password, totp_seed = self.credentials.username, self.credentials.password, self.credentials.totp_seed
        if had_session:
            log.API.debug("Checking the saved session...")
        else:
            log.API.info(f"Logging in as {username}...")
        try:
            verification_code = client.totp_generate_code(totp_seed) if totp_seed else ""
            # With a saved session, login() only checks it (account_info) and logs in again if it has expired.
            await client.login(username, password, verification_code=verification_code)
        except TwoFactorRequired as e:
            self.last_error = "two-factor authentication required"
            await asyncio.to_thread(self._forget_login, client)
            raise AuthError(
                f"Two-factor authentication (2FA) is required for '{username}'. "
                "Please add 'totp_seed' to your credentials."
            ) from e
        except Exception as e:
            if had_session and not client.relogin_attempt and not is_login_required(e):
                self.last_error = str(e)
                log.API.error(f"Could not check the saved session: {e}")
                raise AuthError(f"Could not check the saved session: {e}") from e
            last_json = getattr(client, "last_json", None) or {}
            self.challenge = (
                isinstance(e, ChallengeRequired)
                or "challenge_required" in str(e).lower()
                or last_json.get("message") == "challenge_required"
            )
            self.last_error = "challenge_required" if self.challenge else str(e)
            log.API.error(f"Login failed for {username}: {e}")
            log.API.debug(f"Last API response (last_json): {last_json}")
            await asyncio.to_thread(self._forget_login, client, keep_session=self.challenge)
            raise AuthError(f"Login failed for {username}: {self.last_error}") from e

        await asyncio.to_thread(self._save_settings, client)
        self.last_error, self.challenge = None, False
        if had_session and client.relogin_attempt:
            log.API.info(f"The saved session had expired. Logged in again as {username}.")
        elif had_session:
            log.API.debug("The saved session is valid.")
        else:
            log.API.debug("Login successful. Session saved.")
        return client

    def _forget_login(self, client: Client, keep_session: bool = False) -> None:
        """Save the failed client's device identity; keep its session only if a challenge came after it was issued."""
        self._save_settings(client)
        if not (keep_session and client.authorization_data):
            self.clear_auth(self.session_path)
