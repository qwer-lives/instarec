import asyncio
import json

import pytest

from instarec.instagram import CookieClient, InstagramError, NetworkError, UserInfo, UserNotFoundError, lookup


@pytest.mark.parametrize(
    ("identifier", "expected"),
    [
        ("alice", "alice"),
        ("@alice", "alice"),
        (" https://www.instagram.com/alice/ ", "alice"),
        ("instagram.com/alice/live/", "alice"),
        ("12345", "12345"),
        ("https://www.instagram.com/alice?igsh=MWx0", "alice"),
        ("https://instagram.com/stories/alice/123/", "alice"),
        ("https://WWW.Instagram.com/alice", "alice"),
    ],
)
def test_normalize_identifier(identifier, expected):
    assert lookup.normalize_identifier(identifier) == expected


def test_parse_profile_html_relay_json():
    relay = {"require": [["x", {"data": {"xig_user_by_username": {"pk": "42", "full_name": "Alice A."}}}]]}
    page = f'<script type="application/json">{json.dumps(relay)}</script>'
    assert lookup.parse_profile_html(page, "alice") == UserInfo("42", "alice", "Alice A.")


def test_parse_profile_html_id_pattern_and_title():
    page = '<meta property="og:title" content="Alice &amp; Co (@alice) &#x2022; Instagram">"profile_id":"42"'
    assert lookup.parse_profile_html(page, "alice") == UserInfo("42", "alice", "Alice & Co")


def test_parse_profile_html_without_id():
    assert lookup.parse_profile_html("<html><title>Login • Instagram</title></html>", "alice") is None


def test_resolve_user_numeric_id_makes_no_request(monkeypatch):
    async def fail(*args):
        raise AssertionError("unexpected request")

    monkeypatch.setattr(lookup, "fetch_url", fail)
    assert asyncio.run(lookup.resolve_user("12345")) == UserInfo("12345")


def test_resolve_user_not_found(monkeypatch):
    async def not_found(url, *args):
        return 404, "", url

    monkeypatch.setattr(lookup, "fetch_url", not_found)
    with pytest.raises(UserNotFoundError):
        asyncio.run(lookup.resolve_user("@nobody"))


@pytest.mark.parametrize(
    ("answer", "expected"), [(NetworkError("no route"), NetworkError), ((503, "", ""), InstagramError)]
)
def test_a_failed_lookup_is_not_a_missing_user(monkeypatch, answer, expected):
    async def fetch(url, *args):
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(lookup, "fetch_url", fetch)
    with pytest.raises(expected) as error:
        asyncio.run(lookup.resolve_user("alice"))
    assert not isinstance(error.value, UserNotFoundError)


def test_only_instagram_cookies_are_used(tmp_path):
    path = tmp_path / "cookies.txt"
    domains = {".instagram.com": "ig", ".bank.example": "bank", ".notinstagram.com": "other"}
    lines = [f"{domain}\tTRUE\t/\tTRUE\t0\tcsrftoken\t{value}" for domain, value in domains.items()]
    path.write_text("\n".join(["# Netscape HTTP Cookie File", *lines, ""]))
    assert CookieClient(str(path)).get_cookies() == {"csrftoken": "ig"}


def test_curl_cffi_sets_the_browser_headers():
    # Ours would contradict the Chrome version that it impersonates
    assert not {"user-agent", "accept", "accept-language"} & {name.lower() for name in lookup.BASE_HEADERS}
