"""The library shows the non-Steam games of the account in use, and one bad entry or file hides no other."""

import pytest
import vdf

from vnpatchmanager import steam_paths
from vnpatchmanager.steam_scanner import SteamScanner


@pytest.fixture
def root(tmp_path, monkeypatch):
    monkeypatch.setattr(SteamScanner, "get_steam_root", staticmethod(lambda: tmp_path / "Steam"))
    return tmp_path / "Steam"


def _write(root, account: str, *entries) -> None:
    path = root / "userdata" / account / "config" / "shortcuts.vdf"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(vdf.binary_dumps({"shortcuts": {str(i): entry for i, entry in enumerate(entries)}}))


def _entry(name, exe='"/games/start.exe"', appid=5) -> dict:
    return {"appid": appid, "AppName": name, "Exe": exe}


def _log_in(root, account: str) -> None:
    users = {str(steam_paths.STEAM_ID64_BASE + int(account)): {"AccountName": "a", "MostRecent": "1"}}
    (root / "config").mkdir(parents=True, exist_ok=True)
    (root / "config" / "loginusers.vdf").write_text(vdf.dumps({"users": users}), encoding="utf-8")


def _names() -> list:
    return sorted(game["name"] for game in SteamScanner.get_installed_games().values())


def test_only_the_account_in_use_is_scanned(root):
    _write(root, "10001", _entry("Mine"))
    _write(root, "10002", _entry("Someone else's"))
    _log_in(root, "10001")
    assert _names() == ["Mine"]
    _log_in(root, "10003")  # has no shortcuts yet
    assert _names() == []


def test_every_account_is_scanned_when_the_one_in_use_is_not_known(root):
    _write(root, "10001", _entry("One"))
    _write(root, "10002", _entry("Two", appid=6))
    assert _names() == ["One", "Two"]


def test_a_damaged_file_does_not_hide_the_games_of_another_account(root, caplog):
    _write(root, "10001")
    (root / "userdata" / "10001" / "config" / "shortcuts.vdf").write_bytes(b"\x05damaged")
    _write(root, "10002", _entry("Two"))
    assert _names() == ["Two"]
    assert "Could not read the non-Steam games" in caplog.text


@pytest.mark.parametrize("bad", ["text", _entry("Bad", exe=7), _entry(7), {"AppName": "No program"}])
def test_a_bad_entry_does_not_hide_the_next_one(root, bad):
    _write(root, "10001", bad, _entry("Good"))
    assert _names() == ["Good"]


def test_an_entry_that_cannot_be_looked_at_does_not_hide_the_next_one(root):
    _write(root, "10001", _entry("Too long", exe='"/' + "x" * 5000 + '"'), _entry("Good", appid=6))
    assert "Good" in _names()
