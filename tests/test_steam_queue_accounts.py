"""A waiting change to one Steam profile is applied for the account that queued it, and for no other."""

import json
import os
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
import vdf

from furokuya import luna, steam_guard, steam_paths
from furokuya.gui import steam_gate
from furokuya.gui.app_window import FurokuyaApp
from furokuya.ipc_service import IPCServer
from furokuya.non_steam_manager import NonSteamManager

APP = "900001"
FIRST, SECOND = "10001", "10002"


@pytest.fixture
def steam(furokuya_isolation, monkeypatch):
    """Two accounts on one Steam, LunaTranslator installed, a second Steam install beside it."""
    state = SimpleNamespace(running=False, root=furokuya_isolation.home / ".local" / "share" / "Steam")
    monkeypatch.setattr(steam_guard, "is_steam_running", lambda **_kw: state.running)
    exe = luna.luna_exe_path()
    exe.parent.mkdir(parents=True)
    exe.write_bytes(b"MZ")
    for account in (FIRST, SECOND):
        _profile(state.root, account)
    _log_in(state.root, FIRST)
    return state


def _profile(root: Path, account: str) -> None:
    config = root / "userdata" / account / "config"
    config.mkdir(parents=True)
    apps = {"UserLocalConfigStore": {"Software": {"Valve": {"Steam": {"apps": {APP: {"LaunchOptions": ""}}}}}}}
    (config / "localconfig.vdf").write_text(vdf.dumps(apps), encoding="utf-8")
    entry = {"appid": 5, "AppName": "Old VN", "Exe": '"/old/start.exe"'}
    (config / "shortcuts.vdf").write_bytes(vdf.binary_dumps({"shortcuts": {"0": entry}}))


def _log_in(root: Path, account: str) -> None:
    names = {FIRST: "First Player", SECOND: "Second Player"}
    users = {
        str(steam_paths.STEAM_ID64_BASE + int(known)): {"PersonaName": name, "MostRecent": str(int(known == account))}
        for known, name in names.items()
    }
    path = root / "config" / "loginusers.vdf"
    path.parent.mkdir(exist_ok=True)
    path.write_text(vdf.dumps({"users": users}), encoding="utf-8")


def _state(steam, account: str) -> tuple:
    config = steam.root / "userdata" / account / "config"
    apps = vdf.loads((config / "localconfig.vdf").read_text(encoding="utf-8"))["UserLocalConfigStore"]["Software"]["Valve"]
    names = [e["AppName"] for e in vdf.binary_loads((config / "shortcuts.vdf").read_bytes())["shortcuts"].values()]
    return ("luna-launch" in apps["Steam"]["apps"][APP]["LaunchOptions"], names)


def _change(kind: str, tmp_path: Path) -> dict:
    game = tmp_path / "game"
    game.mkdir(exist_ok=True)
    (game / "start.exe").write_bytes(b"MZ")
    wrapper = str(luna.luna_wrapper_path())
    return {
        "enable": {"kind": "luna_option", "app_id": APP, "enabled": True, "wrapper_path": wrapper},
        "add": {"kind": "add_shortcut", "game_path": str(game), "app_name": "New VN"},
        "remove": {"kind": "remove_shortcut", "app_name": "Old VN", "appid_32": 5},
        "disable": {"kind": "luna_option", "app_id": APP, "enabled": False, "wrapper_path": wrapper},
        "clear": {"kind": "clear_luna", "wrapper_path": wrapper},
    }[kind]


def _apply(steam, root="same") -> dict:
    root = steam.root if root == "same" else root
    manager = NonSteamManager(root, SimpleNamespace(cache={}, catalog_state=lambda: (), get_cached_vns=dict), MagicMock())
    return steam_guard.apply_pending_changes(
        steam_root=root, handlers=steam_guard.default_handlers(root, lambda: manager)
    )


UNTOUCHED = (False, ["Old VN"])
DONE = {"enable": (True, ["Old VN"]), "add": (False, ["Old VN", "New VN"]), "remove": (False, [])}


@pytest.mark.parametrize("kind", DONE)
def test_it_waits_for_the_account_that_queued_it(steam, tmp_path, kind):
    entry = steam_guard.queue_change(_change(kind, tmp_path), steam_root=steam.root)
    assert entry["account"] == FIRST and entry["steam_root"] == str(steam.root)

    _log_in(steam.root, SECOND)
    for _ in range(2):
        summary = _apply(steam)
        assert summary["applied"] == [] == summary["failed"] and summary["pending"] == 1
        assert "'First Player'" in summary["waiting"][0]["reason"]
    assert _state(steam, FIRST) == _state(steam, SECOND) == UNTOUCHED

    _log_in(steam.root, FIRST)
    assert len(_apply(steam)["applied"]) == 1
    assert _state(steam, FIRST) == DONE[kind] and _state(steam, SECOND) == UNTOUCHED
    assert steam_guard.load_pending() == []


@pytest.mark.parametrize("kind", ["disable", "clear"])
def test_switching_off_covers_every_profile_and_waits_for_nobody(steam, tmp_path, kind):
    for account in (FIRST, SECOND):
        _log_in(steam.root, account)
        steam_guard.queue_change(_change("enable", tmp_path), steam_root=steam.root)
        assert len(_apply(steam)["applied"]) == 1
    entry = steam_guard.queue_change(_change(kind, tmp_path), steam_root=steam.root)
    assert "account" not in entry
    (steam.root / "config" / "loginusers.vdf").unlink()  # nobody knows who is logged in
    assert len(_apply(steam)["applied"]) == 1
    assert _state(steam, FIRST) == _state(steam, SECOND) == UNTOUCHED


def test_it_waits_for_the_steam_install_it_was_made_for(steam, tmp_path, furokuya_isolation):
    other = furokuya_isolation.home / steam_paths.FLATPAK_APP / ".local" / "share" / "Steam"
    _profile(other, FIRST)
    _log_in(other, FIRST)
    os.utime(steam.root / "config" / "loginusers.vdf", (time.time() - 60,) * 2)
    steam_guard.queue_change(_change("remove", tmp_path), steam_root=steam.root)
    summary = _apply(steam, None)  # the Flatpak was used last
    assert summary["applied"] == [] and str(steam.root) in summary["waiting"][0]["reason"]
    link = tmp_path / "link"
    link.symlink_to(steam.root)
    assert len(_apply(steam, link)["applied"]) == 1


# ------------------------------------------------------------------ changes with no account


def _strip_account() -> None:
    path = steam_guard.pending_file()
    data = json.loads(path.read_text(encoding="utf-8"))
    for item in data["changes"]:
        del item["account"], item["steam_root"]
    path.write_text(json.dumps(data), encoding="utf-8")


@pytest.mark.parametrize("kind", DONE)
def test_a_change_from_an_older_version_is_not_guessed_but_reported(steam, tmp_path, kind):
    steam_guard.queue_change(_change(kind, tmp_path), steam_root=steam.root)
    _strip_account()
    assert steam_guard.changes_for_plugin(steam_root=steam.root) == []
    summary = _apply(steam)
    assert summary["applied"] == [] and "Make the change again" in summary["failed"][0]["error"]
    assert steam_guard.load_pending() == [] and len(steam_guard.load_failures()) == 1
    assert _state(steam, FIRST) == _state(steam, SECOND) == UNTOUCHED


def test_with_only_one_profile_there_is_nothing_to_guess(furokuya_isolation, steam, tmp_path):
    steam_guard.queue_change(_change("remove", tmp_path), steam_root=steam.root)
    _strip_account()
    (steam.root / "userdata" / SECOND).rename(tmp_path / "gone")
    assert len(_apply(steam)["applied"]) == 1


def test_nothing_is_queued_for_an_unknown_account(steam, tmp_path, monkeypatch):
    (steam.root / "config" / "loginusers.vdf").unlink()
    with pytest.raises(ValueError, match="which Steam account"):
        steam_guard.queue_change(_change("add", tmp_path), steam_root=steam.root)
    steam.running = True
    monkeypatch.setattr(steam_guard, "is_game_mode", lambda: True)
    app = SimpleNamespace(lbl_status=MagicMock(), steam_scanner=SimpleNamespace(get_steam_root=lambda: steam.root))
    cancelled = []
    outcome = steam_gate.gate_steam_write(
        app, _change("add", tmp_path), lambda: None, action="x", on_cancel=lambda: cancelled.append(True)
    )
    assert outcome == steam_gate.CANCELLED and cancelled == [True]
    assert "which Steam account" in app.lbl_status.configure.call_args.kwargs["text"]
    assert steam_guard.load_pending() == []


# ------------------------------------------------------------------ one queue, two accounts


def test_a_change_replaces_only_one_of_the_same_account(steam, tmp_path):
    def queue(kind: str, account: str) -> None:
        _log_in(steam.root, account)
        steam_guard.queue_change(_change(kind, tmp_path), steam_root=steam.root)

    def waiting() -> list:
        return [(c["kind"], c.get("enabled"), c.get("account")) for c in steam_guard.load_pending()]

    for kind in ("enable", "add", "remove"):
        for account in (FIRST, SECOND, FIRST):
            queue(kind, account)
        assert [account for _kind, _on, account in waiting()] == [SECOND, FIRST], kind
        steam_guard.pending_file().unlink()

    queue("enable", FIRST)
    queue("enable", SECOND)
    queue("disable", SECOND)
    assert waiting() == [("luna_option", False, None)], "off is for every profile"
    queue("enable", SECOND)
    assert waiting() == [("luna_option", False, None), ("luna_option", True, SECOND)]
    assert len(_apply(steam)["applied"]) == 2
    assert _state(steam, FIRST)[0] is False and _state(steam, SECOND)[0] is True


def test_the_plugin_is_offered_only_changes_of_the_account_in_use(steam, tmp_path):
    first = steam_guard.queue_change(_change("remove", tmp_path), steam_root=steam.root)
    steam_guard.queue_change(_change("disable", tmp_path), steam_root=steam.root)
    _log_in(steam.root, SECOND)
    second = steam_guard.queue_change(_change("remove", tmp_path), steam_root=steam.root)
    server = IPCServer(service=SimpleNamespace(steam_scanner=SimpleNamespace(get_steam_root=lambda: steam.root)))
    server._steam_client_rpc("steam_client_hello", {"capabilities": list(steam_guard.CHANGE_KINDS)})
    offered = server._steam_client_rpc("steam_changes_list", {})["changes"]
    assert [change["kind"] for change in offered] == ["luna_option", "remove_shortcut"]
    assert offered[1]["id"] == second["id"]
    status = server._steam_client_rpc("steam_changes_status", {})["changes"]
    assert "'First Player'" in status[0]["waiting_for"] and status[0]["id"] == first["id"]
    assert [change["waiting_for"] for change in status[1:]] == [None, None]


def test_the_game_page_does_not_show_another_accounts_change(steam, tmp_path):
    steam_guard.queue_change(_change("enable", tmp_path), steam_root=steam.root)
    assert len(steam_guard.pending_for_app(APP)) == 1
    _log_in(steam.root, SECOND)
    assert steam_guard.pending_for_app(APP) == []


def test_the_window_says_why_a_change_still_waits(steam, tmp_path):
    steam_guard.queue_change(_change("remove", tmp_path), steam_root=steam.root)
    _log_in(steam.root, SECOND)
    app = SimpleNamespace(
        lbl_status=MagicMock(), steam_scanner=SimpleNamespace(get_steam_root=lambda: steam.root),
        run_on_main_thread=lambda fn: fn(), _start_mutation=lambda task: task(),
    )
    FurokuyaApp._apply_pending_steam_changes(app)
    text = app.lbl_status.configure.call_args.kwargs["text"]
    assert text.startswith("1 Steam change(s) still wait.") and "'First Player'" in text
