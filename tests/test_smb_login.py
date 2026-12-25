"""Which login a share is opened with."""

from types import SimpleNamespace
from unittest.mock import patch

import pytest

from tests._games import make_game, snapshot
from vnpatchmanager import VNPatchManagerApp, patch_repository
from vnpatchmanager.config_manager import ConfigManager
from vnpatchmanager.exceptions import PatchSourceError
from vnpatchmanager.patch_execution import PatchExecutionEngine
from vnpatchmanager.patch_repository import PatchRepository, smb_session

SERVER = "nas.example"
SECRET = "-".join(["sample", "share", "credential"])
CONFIG = {
    "mode": "smb", "smb_server": SERVER, "smb_share": "VNShare", "smb_username": "vnuser", "smb_password": SECRET,
}


@pytest.fixture
def client(monkeypatch):
    """What VNPM asks of smbclient, in order."""
    for name, empty in (("_smb_failed", set()), ("_smb_last_used", {}), ("_smb_logins", {}), ("_smb_in_use", 0)):
        monkeypatch.setattr(patch_repository, name, empty)
    calls: list = []

    def register(server, username=None, password=None, **options):
        calls.append(("login", username, password))

    with patch("smbclient.register_session", side_effect=register), \
            patch("smbclient.reset_connection_cache", side_effect=lambda **_k: calls.append("reset")), \
            patch("smbclient.listdir", return_value=[]):
        yield calls


def opened(**changes):
    with smb_session({**CONFIG, **changes}):
        pass


@pytest.mark.parametrize("change", [{"smb_username": "another"}, {"smb_password": SECRET[::-1]}])
def test_a_changed_login_is_used_at_once(client, change):
    opened()
    opened()
    assert client == [("login", "vnuser", SECRET)] * 2
    opened(**change)
    changed = {**CONFIG, **change}
    assert client[2:] == ["reset", ("login", changed["smb_username"], changed["smb_password"])]


def test_a_changed_login_does_not_cut_a_running_copy(client):
    with smb_session(CONFIG):
        with pytest.raises(PatchSourceError, match="Try again in a moment") as caught:
            opened(smb_username="another")
        assert caught.value.reason == "login_busy"
        opened()  # the same login may join
    assert "reset" not in client
    opened(smb_username="another")
    assert client[-2:] == ["reset", ("login", "another", SECRET)]


def test_a_scan_that_waited_for_a_copy_is_not_put_off(client):
    repo = PatchRepository(SimpleNamespace(config={**CONFIG, "smb_username": "another"}))
    with smb_session(CONFIG):
        repo.refresh_patches()
    assert repo.scan_status.reason == "login_busy"
    repo.refresh_patches()
    assert repo.scan_status.state == "complete"


def test_the_password_is_not_kept(client):
    opened()
    kept = repr((patch_repository._smb_logins, patch_repository._smb_last_used, patch_repository._smb_failed))
    assert SERVER in kept and SECRET not in kept and "vnuser" not in kept


# --- no username, and guests ------------------------------------------------------------


@pytest.mark.parametrize("name", ["", "  ", None])
def test_no_username_is_said_without_asking_the_server(client, name):
    repo = PatchRepository(SimpleNamespace(config={**CONFIG, "smb_username": name}))
    repo.refresh_patches()
    assert client == []
    assert (repo.scan_status.state, repo.scan_status.reason) == ("failed", "username_missing")
    assert "needs a username" in repo.scan_status.message and "Guest login" in repo.scan_status.message
    repo.cm.config["smb_username"] = "vnuser"
    repo.refresh_patches()  # at once, not after two minutes
    assert repo.scan_status.state == "complete"


def test_an_apply_without_a_username_says_the_same(client, tmp_path):
    game = make_game(tmp_path)
    before = snapshot(game)
    action = {"type": "copy_file", "source": "a.bin", "destination": "{game_dir}/"}
    record = {"name": "Sample VN", "path": str(game), "library_path": str(tmp_path)}
    source = {"steam_app_id": 900001, "patch_source_dir": rf"\\{SERVER}\VNShare\Alpha", "actions": [action]}
    manager = SimpleNamespace(config={**CONFIG, "smb_username": ""})
    with pytest.raises(PatchSourceError, match="needs a username"):
        PatchExecutionEngine.apply_patch(record, source, manager, lambda _line: None)
    assert client == [] and snapshot(game) == before


@pytest.fixture
def guest(client):
    """The connection of a guest: what the login and the share were asked for."""
    asked: list = []
    session = SimpleNamespace(tree_connect_table={})

    class Tree:
        def __init__(self, of, name):
            assert of is session
            self.share_name = name

        def connect(self, require_secure_negotiate=True):
            asked.append((self.share_name, require_secure_negotiate))
            session.tree_connect_table[len(asked)] = self

    def register(server, **options):
        asked.append((server, options))
        return session

    with patch("smbclient.register_session", side_effect=register), patch("smbprotocol.tree.TreeConnect", Tree):
        yield asked


def test_a_guest_login(guest):
    repo = PatchRepository(SimpleNamespace(config={**CONFIG, "smb_guest": True}))
    repo.refresh_patches()
    login = {"username": "Guest", "password": "", "require_signing": False, "connection_timeout": 4}
    assert guest == [(SERVER, login), (r"\\nas.example\VNShare", False)]
    assert repo.scan_status.state == "complete"
    repo.refresh_patches()
    assert guest[2:] == [(SERVER, login)]  # the share is connected already


def test_signing_is_left_out_for_guests_only(client):
    with patch("smbclient.register_session") as register:
        opened()
    assert "require_signing" not in register.call_args.kwargs


def test_a_guest_connection_is_not_used_for_an_account(client, guest):
    opened(smb_guest=True)
    opened()
    assert client == ["reset"]
    assert guest[-1] == (SERVER, {"username": "vnuser", "password": SECRET})


def test_a_server_that_takes_a_wrong_name_for_a_guest(client):
    refused = Exception("SMB encryption or signing was required but session was authenticated as a guest")
    repo = PatchRepository(SimpleNamespace(config=dict(CONFIG)))
    with patch("smbclient.register_session", side_effect=refused):
        repo.refresh_patches()
    assert repo.scan_status.reason == "login_refused"
    assert "does not know this username" in repo.scan_status.message


@pytest.fixture
def app(temp_config_dir):
    with patch.object(VNPatchManagerApp, "refresh_data"):
        window = VNPatchManagerApp()
    window.withdraw()
    yield window
    window.destroy()


def test_the_guest_switch_in_settings(app, monkeypatch):
    monkeypatch.setattr(app, "refresh_data", lambda *_a, **_k: None)
    app._set_connection("smb")
    assert ConfigManager().config["smb_guest"] is False
    app._settings_index = app._settings_targets().index(app.switch_smb_guest)
    app._activate_settings()  # the A button
    assert app._settings_has_unsaved_edits()
    app._reset_settings_form()
    assert not app.switch_smb_guest.get()
    app._set_connection("smb")  # Discard went back to the local folder
    app._activate_settings()
    app.save_settings()
    assert ConfigManager().config["smb_guest"] is True
    app._set_connection("local")
    assert app.switch_smb_guest not in app._settings_targets()


def test_empty_fields_say_what_they_are_for(app):
    entry = app.smb_entries["smb_username"]
    assert entry._entry.get() == "Required" and entry.get() == ""
