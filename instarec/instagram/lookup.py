import html
import json
import re
from dataclasses import dataclass
from typing import Any

from curl_cffi.requests import AsyncSession as CffiAsyncSession
from curl_cffi.requests.errors import RequestsError as CffiRequestsError

from .. import log
from .exceptions import AuthError, InstagramError, UserNotFoundError

TIMEOUT_SECONDS = 10

BASE_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/120.0.0.0 Safari/537.36"
    ),
    "x-ig-app-id": "936619743392459",
    "x-asbd-id": "198387",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}

PROFILE_URL = "https://www.instagram.com/{username}/"
WEB_PROFILE_INFO_URL = "https://i.instagram.com/api/v1/users/web_profile_info/?username={username}"
ID_PATTERNS = (
    r'"profile_id":"(\d+)"',
    r"profilePage_(\d+)",
    r'"user_id":"(\d+)"',
    r'"owner":\s*\{\s*"id":\s*"(\d+)"',
    r"/api/v1/feed/user/(\d+)/",
)


@dataclass(frozen=True)
class UserInfo:
    user_id: str
    username: str | None = None
    full_name: str | None = None


def normalize_identifier(identifier: str) -> str:
    """A username or user ID from a profile URL, `@username` or bare value."""
    clean = identifier.strip()
    if "instagram.com/" in clean:
        clean = clean.rstrip("/").split("instagram.com/")[-1].split("/")[0]
    return clean.lstrip("@").strip()


async def fetch_url(
    url: str, headers: dict[str, str], cookies: dict[str, str], proxy: str | None
) -> tuple[int, str, str]:
    try:
        async with CffiAsyncSession(impersonate="chrome") as session:
            resp = await session.get(url, headers=headers, cookies=cookies, proxy=proxy, timeout=TIMEOUT_SECONDS)
            return resp.status_code, resp.text, str(resp.url)
    except (TimeoutError, CffiRequestsError) as e:
        raise AuthError(f"Network error querying Instagram ({type(e).__name__}): {e}") from e


def _find_relay_user(value: Any) -> dict | None:
    if isinstance(value, dict):
        if isinstance(value.get("xig_user_by_username"), dict):
            return value["xig_user_by_username"]
        values = value.values()
    elif isinstance(value, list):
        values = value
    else:
        return None
    return next((user for item in values if (user := _find_relay_user(item))), None)


def _display_name(html_text: str, username: str) -> str | None:
    title = re.search(r'<meta\s+property="og:title"\s+content="([^"]+)"', html_text, re.IGNORECASE) or re.search(
        r"<title>([^<]+)</title>", html_text, re.IGNORECASE
    )
    if not title:
        return None
    name = re.search(r"^(.*?)\s*\(@" + re.escape(username) + r"\)", html.unescape(title.group(1)), re.IGNORECASE)
    if not name:
        return None
    return name.group(1).strip() or None


def parse_profile_html(html_text: str, username: str) -> UserInfo | None:
    """User ID, username and display name from a profile page (Relay JSON first, then ID patterns)."""
    for script_match in re.finditer(
        r'<script[^>]*type=["\']application/json["\'][^>]*>(.*?)</script>', html_text, re.DOTALL
    ):
        script_content = script_match.group(1)
        if '"xig_user_by_username"' not in script_content:
            continue
        try:
            user = _find_relay_user(json.loads(script_content))
        except ValueError:
            log.API.debug("Relay JSON script parsing failed.")
            continue
        if user and (user.get("pk") or user.get("id")):
            return UserInfo(
                str(user.get("pk") or user.get("id")), user.get("username") or username, user.get("full_name") or None
            )

    id_match = next((match for pattern in ID_PATTERNS if (match := re.search(pattern, html_text))), None)
    if not id_match:
        return None
    return UserInfo(id_match.group(1), username, _display_name(html_text, username))


async def _fetch_web_profile_info(
    username: str, headers: dict[str, str], cookies: dict[str, str], proxy: str | None
) -> UserInfo | None:
    headers = {**headers, "x-asbd-id": "198387", "Referer": PROFILE_URL.format(username=username)}
    try:
        status_code, text, _ = await fetch_url(WEB_PROFILE_INFO_URL.format(username=username), headers, cookies, proxy)
        if status_code == 200:
            user = json.loads(text).get("data", {}).get("user", {})
            if user and (user.get("id") or user.get("pk")):
                return UserInfo(
                    str(user.get("id") or user.get("pk")),
                    user.get("username") or username,
                    user.get("full_name") or None,
                )
    except Exception as e:
        log.API.debug(f"web_profile_info fetch failed: {e}")
    return None


async def resolve_user(
    identifier: str,
    headers: dict[str, str] | None = None,
    cookies: dict[str, str] | None = None,
    proxy: str | None = None,
) -> UserInfo:
    """Resolve a username, `@username` or profile URL to a `UserInfo`; numeric IDs are returned without a request."""
    username = normalize_identifier(identifier).lower()
    if username.isdigit():
        return UserInfo(username)

    headers = headers or BASE_HEADERS
    cookies = cookies or {}
    profile_url = PROFILE_URL.format(username=username)
    log.API.debug(f"Fetching user profile page via curl_cffi: {profile_url}")

    status_code = None
    html_text = ""
    final_url = ""
    try:
        status_code, html_text, final_url = await fetch_url(profile_url, headers, cookies, proxy)
    except Exception as e:
        log.API.debug(f"Profile HTML network request failed for '{username}': {e}")

    if status_code == 404:
        raise UserNotFoundError(f"User '{username}' does not exist.")
    if status_code in (401, 403):
        raise AuthError(f"Authentication failed (Status {status_code}). Your session or cookies may be expired.")
    if status_code == 429:
        raise InstagramError(f"Too many requests (429) for {profile_url}")

    if html_text and (user := parse_profile_html(html_text, username)):
        log.API.debug(f"Resolved user ID '{user.user_id}' for '{username}' from profile HTML")
        return user

    log.API.debug(f"Attempting web_profile_info fallback for '{username}'")
    if user := await _fetch_web_profile_info(username, headers, cookies, proxy):
        log.API.debug(f"Resolved user ID '{user.user_id}' via web_profile_info for '{username}'")
        return user

    if "/accounts/login" in final_url or "/login" in final_url:
        raise AuthError("Instagram redirected to the login page. Authentication is required or cookies are expired.")

    raise UserNotFoundError(f"User '{username}' does not exist.")
