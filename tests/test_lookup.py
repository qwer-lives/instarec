import asyncio
import json

import pytest

from instarec.instagram import UserInfo, UserNotFoundError, lookup


@pytest.mark.parametrize(
    ("identifier", "expected"),
    [
        ("alice", "alice"),
        ("@alice", "alice"),
        (" https://www.instagram.com/alice/ ", "alice"),
        ("instagram.com/alice/live/", "alice"),
        ("12345", "12345"),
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
