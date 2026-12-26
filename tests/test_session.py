import asyncio
import json
from pathlib import Path

import pytest
from aiograpi.exceptions import ClientConnectionError, LoginRequired

from instarec.instagram import AuthError, Credentials, InstagramSession, load_credentials
from instarec.instagram import session as session_module


def test_load_credentials(tmp_path):
    path = tmp_path / "credentials.json"
    path.write_text(json.dumps({"username": " alice ", "password": "pw", "2fa_seed": "ABCD EFGH"}))
    assert load_credentials(path) == Credentials("alice", "pw", "ABCDEFGH")


def test_load_credentials_errors(tmp_path):
    with pytest.raises(FileNotFoundError):
        load_credentials(tmp_path / "missing.json")
    path = tmp_path / "credentials.json"
    for content in (b'{"username": "alice"}', b"[]", b"\xff"):
        path.write_bytes(content)
        with pytest.raises(AuthError):
            load_credentials(path)


def test_clear_auth_keeps_device_identity(tmp_path):
    path = tmp_path / "session.json"
    path.write_text(json.dumps({"uuids": {"uuid": "u"}, "user_agent": "ua", "authorization_data": {"sessionid": "s"}}))
    InstagramSession.clear_auth(path)
    assert json.loads(path.read_text()) == {"uuids": {"uuid": "u"}, "user_agent": "ua"}


def test_clear_auth_without_device_identity_deletes_file(tmp_path):
    path = tmp_path / "session.json"
    path.write_text(json.dumps({"authorization_data": {"sessionid": "s"}}))
    InstagramSession.clear_auth(path)
    assert not path.exists()


class FakeClient:
    def __init__(self, error: Exception | None = None):
        self.error = error
        self.requests = []

    async def private_request(self, endpoint, **kwargs):
        self.requests.append(endpoint)
        if self.error:
            raise self.error
        return {"ok": True}


def test_private_request_logs_in_again_on_login_required(tmp_path):
    session = InstagramSession(Credentials("alice", "pw"), tmp_path / "session.json")
    expired, fresh = FakeClient(LoginRequired("expired")), FakeClient()
    session.client = expired

    async def login():
        return fresh

    session._login = login
    assert asyncio.run(session.private_request("live/1/info/")) == {"ok": True}
    assert expired.requests == ["live/1/info/"]
    assert fresh.requests == ["live/1/info/"]
    assert session.client is fresh


class FakeLoginClient:
    relogin_attempt = 0

    def __init__(self, login_error: Exception | None = None, **kwargs):
        self.login_error = login_error
        self.user_id = None
        self.logins = 0

    def load_settings(self, path, override_app_version=False):
        self.user_id = 1

    def set_retry_config(self, **kwargs):
        pass

    async def login(self, username, password, verification_code=""):
        self.logins += 1
        if self.login_error:
            raise self.login_error
        return True

    def dump_settings(self, path):
        path.write_text(json.dumps({"uuids": {"uuid": "u"}, "authorization_data": {"sessionid": "new"}}))


def saved_session(tmp_path, monkeypatch, login_error=None):
    path = tmp_path / "session.json"
    path.write_text(json.dumps({"uuids": {"uuid": "u"}, "authorization_data": {"sessionid": "old"}}))
    monkeypatch.setattr(session_module, "Client", lambda **kwargs: FakeLoginClient(login_error))
    return InstagramSession(Credentials("alice", "pw"), path), path


def test_saved_session_is_checked_with_login(tmp_path, monkeypatch):
    session, _ = saved_session(tmp_path, monkeypatch)
    client = asyncio.run(session.get_client())
    assert client.logins == 1


def test_network_error_while_checking_keeps_saved_session(tmp_path, monkeypatch):
    session, path = saved_session(tmp_path, monkeypatch, ClientConnectionError("network down"))
    with pytest.raises(AuthError):
        asyncio.run(session.get_client())
    assert json.loads(path.read_text())["authorization_data"] == {"sessionid": "old"}
    assert session.client is None


def test_session_file_is_private_and_survives_a_failed_save(tmp_path, monkeypatch):
    session, path = saved_session(tmp_path, monkeypatch)
    client = asyncio.run(session.get_client())
    asyncio.run(session.save())
    assert path.stat().st_mode & 0o777 == 0o600
    saved = path.read_text()

    def fail(temporary):
        temporary.write_text("{")
        raise OSError("disk full")

    client.dump_settings = fail
    asyncio.run(session.save())
    assert path.read_text() == saved


def test_a_login_that_cannot_be_cleared_does_not_hide_the_login_error(tmp_path, monkeypatch, caplog):
    session, path = saved_session(tmp_path, monkeypatch)
    saved = path.read_text()

    def replace(self, target):
        raise OSError("disk full")

    monkeypatch.setattr(Path, "replace", replace)
    InstagramSession.clear_auth(path)
    assert path.read_text() == saved
    assert "Could not clear the login" in caplog.text
    assert session.client is None
