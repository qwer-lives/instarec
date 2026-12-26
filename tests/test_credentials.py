import json

import pytest

from instarec.instagram import credentials


@pytest.fixture
def config_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(credentials, "CONFIG_DIR", tmp_path)
    return tmp_path


def test_each_account_has_its_own_session(config_dir):
    default = config_dir / "credentials.json"
    paths = {credentials.session_path(name, default) for name in ("alice", "Alice", "bob", "b/o:b@example.com")}
    assert {path.name for path in paths} == {
        "session_alice.json",
        "session_bob.json",
        "session_b_o_b@example.com.json",
    }


def test_the_shared_session_goes_to_the_default_account(config_dir):
    (config_dir / "session.json").write_text("login")
    default, other = config_dir / "credentials.json", config_dir / "other.json"
    default.touch()
    assert not credentials.session_path("bob", other).exists()
    assert credentials.session_path("alice", default).read_text() == "login"
    assert credentials.session_path("alice", default).read_text() == "login"
    assert not (config_dir / "session.json").exists()


def test_the_shared_session_goes_to_the_only_account(config_dir, tmp_path):
    (config_dir / "session.json").write_text("login")
    assert credentials.session_path("alice", tmp_path / "mine.json").read_text() == "login"


def test_an_existing_session_is_not_replaced_by_the_shared_one(config_dir):
    (config_dir / "session.json").write_text("old")
    (config_dir / "session_alice.json").write_text("new")
    assert credentials.session_path("alice", config_dir / "credentials.json").read_text() == "new"


def test_the_client_uses_the_session_of_its_account(config_dir):
    file = config_dir / "bob.json"
    file.write_text(json.dumps({"username": "bob", "password": "pw"}))
    session = credentials.load_session(file, None)
    assert (session.credentials.username, session.session_path) == ("bob", config_dir / "session_bob.json")
