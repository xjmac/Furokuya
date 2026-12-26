"""Non-Steam shortcuts are matched by their executable, never by name alone.

Register updates only the fields VNPM owns, a different shortcut with the same
name is left alone unless the user agreed to replace it, remove deletes only
the shortcut with the matching appid or Exe, new entries use max+1, bad entries
are skipped, shortcuts.vdf is backed up first, and writes run one at a time.
"""

import sys
import threading
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from vnpatchmanager import steam_guard
from vnpatchmanager.non_steam_manager import NonSteamManager, calculate_shortcut_appid
from vnpatchmanager.shortcuts_vdf import (
    ShortcutRef,
    load_shortcuts_vdf,
    shortcuts_write_lock,
    write_shortcuts_vdf,
)

LUNA_OPTION = '"/home/user/.local/share/vnpm/bin/luna-launch" %command%'


def _manager(steam_root: Path) -> NonSteamManager:
    scanner = MagicMock()
    scanner.bundled_db = {}
    return NonSteamManager(steam_root=steam_root, vndb_scanner=scanner, cover_manager=MagicMock())


def _shortcuts(steam_root: Path, entries: dict) -> Path:
    path = steam_root / "userdata" / "10001" / "config" / "shortcuts.vdf"
    path.parent.mkdir(parents=True, exist_ok=True)
    write_shortcuts_vdf(path, {"shortcuts": entries})
    return path


def _game(tmp_path: Path) -> Path:
    game = tmp_path / "games" / "SampleVN"
    game.mkdir(parents=True)
    (game / "Sample.exe").write_bytes(b"MZ")
    return game


def _backups(path: Path) -> list:
    return sorted(path.parent.glob("shortcuts.vdf*.bak"))


# ------------------------------------------------------------------ register


def test_register_leaves_unrelated_shortcut_with_same_name_alone(tmp_path):
    steam_root = tmp_path / "Steam"
    other = {
        "appid": -100, "AppName": "Sample VN", "Exe": '"/home/user/other/start.exe"',
        "LaunchOptions": LUNA_OPTION, "LastPlayTime": 1700000000,
    }
    path = _shortcuts(steam_root, {"0": dict(other)})
    before = path.read_bytes()

    ok, msg, _aid = _manager(steam_root).register_non_steam_game(
        _game(tmp_path), "Sample VN", custom_artwork={"portrait": None}
    )

    assert ok is False
    assert "already exists" in msg
    assert path.read_bytes() == before
    assert load_shortcuts_vdf(path)["shortcuts"] == {"0": other}


def test_register_replaces_same_name_shortcut_only_when_confirmed(tmp_path):
    steam_root = tmp_path / "Steam"
    path = _shortcuts(steam_root, {"0": {
        "appid": -100, "AppName": "Sample VN", "Exe": '"/home/user/other/start.exe"',
        "LaunchOptions": LUNA_OPTION, "LastPlayTime": 1700000000, "tags": {"0": "Mine"},
    }})
    game = _game(tmp_path)

    ok, _msg, aid = _manager(steam_root).register_non_steam_game(
        game, "Sample VN", custom_artwork={"portrait": None}, replace_same_name=True
    )

    assert ok
    entries = load_shortcuts_vdf(path)["shortcuts"]
    assert list(entries) == ["0"]
    entry = entries["0"]
    assert entry["Exe"] == f'"{game / "Sample.exe"}"'
    assert entry["appid"] & 0xFFFFFFFF == aid
    assert entry["LaunchOptions"] == LUNA_OPTION
    assert entry["LastPlayTime"] == 1700000000
    assert entry["tags"] == {"0": "Mine"}
    assert len(_backups(path)) == 1


def test_register_same_exe_updates_only_vnpm_fields_and_backs_up(tmp_path):
    steam_root = tmp_path / "Steam"
    game = _game(tmp_path)
    exe = game / "Sample.exe"
    signed, _ = calculate_shortcut_appid(str(exe), "Old Title")
    path = _shortcuts(steam_root, {
        "0": {"appid": -5, "AppName": "Another VN", "Exe": '"/home/user/c/c.exe"'},
        "1": {
            "appid": signed, "AppName": "Old Title", "Exe": f'"{exe}"', "StartDir": '"/old/"',
            "LaunchOptions": LUNA_OPTION, "LastPlayTime": 1700000000,
            "tags": {"0": "Favorites"}, "IsHidden": 1, "icon": "/home/user/icon.png",
        },
    })
    original = path.read_bytes()

    ok, _msg, aid = _manager(steam_root).register_non_steam_game(
        game, "Sample VN", custom_artwork={"portrait": None}
    )

    assert ok
    entries = load_shortcuts_vdf(path)["shortcuts"]
    assert sorted(entries) == ["0", "1"]
    entry = entries["1"]
    assert entry["AppName"] == "Sample VN"
    assert entry["StartDir"] == f'"{game}/"'
    assert entry["appid"] & 0xFFFFFFFF == aid
    assert entry["LaunchOptions"] == LUNA_OPTION
    assert entry["LastPlayTime"] == 1700000000
    assert entry["tags"] == {"0": "Favorites"}
    assert entry["IsHidden"] == 1
    assert entry["icon"] == "/home/user/icon.png"
    assert entries["0"]["AppName"] == "Another VN"
    backups = _backups(path)
    assert len(backups) == 1
    assert backups[0].read_bytes() == original


def test_register_new_entry_uses_max_plus_one_and_skips_bad_entries(tmp_path):
    steam_root = tmp_path / "Steam"
    path = _shortcuts(steam_root, {
        "0": {"appid": -1, "AppName": "First VN", "Exe": '"/home/user/a/a.exe"'},
        "1": "not an entry",
        "3": {"appid": -3, "AppName": "Third VN", "Exe": '"/home/user/c/c.exe"'},
    })

    ok, _msg, _aid = _manager(steam_root).register_non_steam_game(
        _game(tmp_path), "Sample VN", custom_artwork={"portrait": None}
    )

    assert ok
    entries = load_shortcuts_vdf(path)["shortcuts"]
    assert sorted(entries) == ["0", "1", "3", "4"]
    assert entries["1"] == "not an entry"
    assert entries["3"]["AppName"] == "Third VN"
    assert entries["4"]["AppName"] == "Sample VN"


def test_find_same_name_shortcuts_reports_conflict_without_writing(tmp_path):
    steam_root = tmp_path / "Steam"
    path = _shortcuts(steam_root, {
        "0": {"appid": -100, "AppName": "Sample VN", "Exe": '"/home/user/other/start.exe"'},
    })
    before = path.read_bytes()
    found = _manager(steam_root).find_same_name_shortcuts(_game(tmp_path), "Sample VN")
    assert [(item["user"], item["Exe"]) for item in found] == [("10001", "/home/user/other/start.exe")]
    assert path.read_bytes() == before
    assert _backups(path) == []


# ------------------------------------------------------------------ remove


def test_remove_deletes_only_the_shortcut_with_matching_appid(tmp_path):
    steam_root = tmp_path / "Steam"
    exe_a = "/home/user/a/Sample.exe"
    path = _shortcuts(steam_root, {
        "0": {"appid": -1, "AppName": "Sample VN", "Exe": f'"{exe_a}"'},
        "1": {"appid": -2, "AppName": "Sample VN", "Exe": '"/home/user/b/Other.exe"'},
        "2": "not an entry",
        "3": {"appid": -3, "AppName": "Another VN", "Exe": '"/home/user/c/c.exe"'},
    })
    _, aid_a = calculate_shortcut_appid(exe_a, "Sample VN")

    ok, _ = _manager(steam_root).remove_non_steam_game("Sample VN", appid_32=aid_a)

    assert ok
    entries = load_shortcuts_vdf(path)["shortcuts"]
    assert list(entries) == ["0", "1", "2"]
    assert entries["0"]["Exe"] == '"/home/user/b/Other.exe"'
    assert entries["1"] == "not an entry"
    assert entries["2"]["AppName"] == "Another VN"
    assert len(_backups(path)) == 1


def test_remove_by_exe_path(tmp_path):
    steam_root = tmp_path / "Steam"
    path = _shortcuts(steam_root, {
        "0": {"appid": -1, "AppName": "Sample VN", "Exe": '"/home/user/a/Sample.exe"'},
        "1": {"appid": -2, "AppName": "Sample VN", "Exe": '"/home/user/b/Other.exe"'},
    })
    ok, _ = _manager(steam_root).remove_non_steam_game("Sample VN", exe_path="/home/user/a/Sample.exe")
    assert ok
    entries = load_shortcuts_vdf(path)["shortcuts"]
    assert [e["Exe"] for e in entries.values()] == ['"/home/user/b/Other.exe"']


def test_remove_without_a_stable_key_changes_nothing(tmp_path):
    steam_root = tmp_path / "Steam"
    path = _shortcuts(steam_root, {
        "0": {"appid": -1, "AppName": "Sample VN", "Exe": '"/home/user/a/Sample.exe"'},
    })
    before = path.read_bytes()
    ok, msg = _manager(steam_root).remove_non_steam_game("Sample VN")
    assert ok is False
    assert "Nothing was removed" in msg
    assert path.read_bytes() == before


def test_remove_keeps_other_shortcuts_grid_art(tmp_path):
    steam_root = tmp_path / "Steam"
    exe_a = "/home/user/a/Sample.exe"
    _shortcuts(steam_root, {
        "0": {"appid": -1, "AppName": "Sample VN", "Exe": f'"{exe_a}"'},
        "1": {"appid": -2, "AppName": "Sample VN", "Exe": '"/home/user/b/Other.exe"'},
    })
    _, aid_a = calculate_shortcut_appid(exe_a, "Sample VN")
    _, aid_b = calculate_shortcut_appid("/home/user/b/Other.exe", "Sample VN")
    grid = steam_root / "userdata" / "10001" / "config" / "grid"
    grid.mkdir()
    (grid / f"{aid_a}p.jpg").write_bytes(b"a")
    (grid / f"{aid_b}p.jpg").write_bytes(b"b")

    ok, _ = _manager(steam_root).remove_non_steam_game("Sample VN", appid_32=aid_a)

    assert ok
    assert not (grid / f"{aid_a}p.jpg").exists()
    assert (grid / f"{aid_b}p.jpg").read_bytes() == b"b"


# ------------------------------------------------------------------ one write at a time


def test_register_waits_for_another_shortcuts_write(tmp_path):
    steam_root = tmp_path / "Steam"
    path = _shortcuts(steam_root, {})
    before = path.read_bytes()
    game = _game(tmp_path)
    result = {}

    with shortcuts_write_lock():
        worker = threading.Thread(
            target=lambda: result.update(
                value=_manager(steam_root).register_non_steam_game(game, "Sample VN", custom_artwork={"portrait": None})
            )
        )
        worker.start()
        worker.join(timeout=0.5)
        assert worker.is_alive()
        assert path.read_bytes() == before

    worker.join(timeout=10)
    assert not worker.is_alive()
    assert result["value"][0] is True
    assert [e["AppName"] for e in load_shortcuts_vdf(path)["shortcuts"].values()] == ["Sample VN"]


def test_backups_are_bounded(tmp_path):
    steam_root = tmp_path / "Steam"
    path = _shortcuts(steam_root, {})
    game = _game(tmp_path)
    manager = _manager(steam_root)
    for _ in range(8):
        assert manager.register_non_steam_game(game, "Sample VN", custom_artwork={"portrait": None})[0]
    assert len(_backups(path)) == 5


# ------------------------------------------------------------------ pending queue


def test_pending_shortcut_changes_keep_their_stable_key(tmp_path):
    share = tmp_path / "share"
    with pytest.raises(ValueError):
        steam_guard.queue_change({"kind": "remove_shortcut", "app_name": "Sample VN"}, share_dir=share)

    steam_guard.queue_change(
        {"kind": "remove_shortcut", "app_name": "Sample VN", "appid_32": 900001}, share_dir=share
    )
    steam_guard.queue_change(
        {"kind": "remove_shortcut", "app_name": "Sample VN", "appid_32": 900002}, share_dir=share
    )
    steam_guard.queue_change(
        {"kind": "add_shortcut", "game_path": "/home/user/games/SampleVN", "app_name": "Sample VN",
         "replace_same_name": True},
        share_dir=share,
    )
    pending = steam_guard.load_pending(share)
    assert [(p["kind"], p.get("appid_32")) for p in pending] == [
        ("remove_shortcut", 900001), ("remove_shortcut", 900002), ("add_shortcut", None),
    ]
    assert pending[2]["replace_same_name"] is True


def test_pending_add_without_confirm_leaves_same_name_shortcut(tmp_path):
    steam_root = tmp_path / "Steam"
    path = _shortcuts(steam_root, {"0": {
        "appid": -100, "AppName": "Sample VN", "Exe": '"/home/user/other/start.exe"', "LaunchOptions": LUNA_OPTION,
    }})
    game = _game(tmp_path)
    share = tmp_path / "share"
    steam_guard.queue_change(
        {"kind": "add_shortcut", "game_path": str(game), "app_name": "Sample VN"}, share_dir=share
    )
    manager = _manager(steam_root)
    handlers = steam_guard.default_handlers(steam_root, non_steam_manager=lambda: manager)

    summary = steam_guard.apply_pending_changes(steam_root=steam_root, handlers=handlers, share_dir=share)

    assert summary["applied"] == []
    assert len(summary["failed"]) == 1
    assert load_shortcuts_vdf(path)["shortcuts"]["0"]["Exe"] == '"/home/user/other/start.exe"'


# ------------------------------------------------------------------ installer helper


def test_installer_register_uses_max_plus_one_and_keeps_user_fields(tmp_path):
    from scripts import add_to_steam

    user = tmp_path / "Steam" / "userdata" / "10001"
    launcher = Path("/home/user/.local/share/vnpm/bin/vnpm")
    signed, _ = add_to_steam.calculate_shortcut_appid(str(launcher), add_to_steam.APP_NAME)
    path = user / "config" / "shortcuts.vdf"
    path.parent.mkdir(parents=True)
    write_shortcuts_vdf(path, {"shortcuts": {
        "0": {"appid": -1, "AppName": "Sample VN", "Exe": '"/home/user/a/a.exe"'},
        "2": {"appid": -2, "AppName": "Another VN", "Exe": '"/home/user/b/b.exe"'},
    }})

    assert add_to_steam.register_shortcut(launcher, tmp_path / "assets", [user]) == 1
    entries = load_shortcuts_vdf(path)["shortcuts"]
    assert sorted(entries) == ["0", "2", "3"]
    assert entries["2"]["AppName"] == "Another VN"
    assert entries["3"]["AppName"] == add_to_steam.APP_NAME
    assert len(_backups(path)) == 1

    entries["3"]["LaunchOptions"] = "-fullscreen"
    entries["3"]["LastPlayTime"] = 1700000000
    write_shortcuts_vdf(path, {"shortcuts": entries})
    assert add_to_steam.register_shortcut(launcher, tmp_path / "assets", [user]) == 1
    again = load_shortcuts_vdf(path)["shortcuts"]
    assert sorted(again) == ["0", "2", "3"]
    assert again["3"]["LaunchOptions"] == "-fullscreen"
    assert again["3"]["LastPlayTime"] == 1700000000
    assert again["3"]["appid"] == signed


def test_installer_register_leaves_other_same_name_shortcut(tmp_path, capsys):
    from scripts import add_to_steam

    user = tmp_path / "Steam" / "userdata" / "10001"
    path = user / "config" / "shortcuts.vdf"
    path.parent.mkdir(parents=True)
    old = {"appid": -1, "AppName": add_to_steam.APP_NAME, "Exe": '"/home/user/old/vnpm"', "LaunchOptions": "-x"}
    write_shortcuts_vdf(path, {"shortcuts": {"0": dict(old), "1": "not an entry"}})

    launcher = Path("/home/user/.local/share/vnpm/bin/vnpm")
    assert add_to_steam.register_shortcut(launcher, tmp_path / "assets", [user]) == 1
    entries = load_shortcuts_vdf(path)["shortcuts"]
    assert entries["0"] == old
    assert entries["1"] == "not an entry"
    assert entries["2"]["Exe"] == f'"{launcher}"'
    assert "Left another" in capsys.readouterr().out


def test_installer_remove_deletes_only_this_launcher(tmp_path):
    from scripts import add_to_steam

    user = tmp_path / "Steam" / "userdata" / "10001"
    path = user / "config" / "shortcuts.vdf"
    path.parent.mkdir(parents=True)
    launcher = Path("/home/user/.local/share/vnpm/bin/vnpm")
    signed, aid = add_to_steam.calculate_shortcut_appid(str(launcher), add_to_steam.APP_NAME)
    _, other_aid = add_to_steam.calculate_shortcut_appid("/home/user/old/vnpm", add_to_steam.APP_NAME)
    write_shortcuts_vdf(path, {"shortcuts": {
        "0": {"appid": signed, "AppName": add_to_steam.APP_NAME, "Exe": f'"{launcher}"'},
        "1": {"appid": -1, "AppName": add_to_steam.APP_NAME, "Exe": '"/home/user/old/vnpm"'},
        "2": "not an entry",
    }})
    grid = user / "config" / "grid"
    grid.mkdir()
    (grid / f"{aid}p.jpg").write_bytes(b"mine")
    (grid / f"{aid}9p.jpg").write_bytes(b"someone else")
    (grid / f"{other_aid}p.jpg").write_bytes(b"old")

    assert add_to_steam.remove_shortcut(launcher, userdata_dirs=[user]) == 1
    entries = load_shortcuts_vdf(path)["shortcuts"]
    assert entries == {
        "0": {"appid": -1, "AppName": add_to_steam.APP_NAME, "Exe": '"/home/user/old/vnpm"'},
        "1": "not an entry",
    }
    assert not (grid / f"{aid}p.jpg").exists()
    assert (grid / f"{aid}9p.jpg").exists()
    assert (grid / f"{other_aid}p.jpg").exists()
    assert len(_backups(path)) == 1


def test_installer_remove_cli_passes_the_launcher(monkeypatch):
    from scripts import add_to_steam

    seen = []
    monkeypatch.setattr(add_to_steam, "remove_shortcut", lambda exe=None: seen.append(exe))
    monkeypatch.setattr(sys, "argv", ["add_to_steam.py", "--remove", "/home/user/.local/share/vnpm/bin/vnpm"])
    add_to_steam.main()
    assert seen == [Path("/home/user/.local/share/vnpm/bin/vnpm")]


def test_uninstall_removes_only_this_installs_shortcut():
    text = (Path(__file__).resolve().parent.parent / "uninstall.sh").read_text(encoding="utf-8")
    assert '"${STEAM_HELPER}" --remove "${INSTALL_DIR}/bin/vnpm"' in text


# ------------------------------------------------------------------ GUI


@pytest.fixture
def gui_app(temp_config_dir):
    from vnpatchmanager.gui import VNPatchManagerApp

    with patch.object(VNPatchManagerApp, "refresh_data"):
        app = VNPatchManagerApp()
    app.withdraw()
    yield app
    try:
        app.destroy()
    except Exception:
        pass


def _fill_modal(app, game: Path):
    from vnpatchmanager.gui.modals.non_steam_modal import show_add_non_steam_modal

    modal = show_add_non_steam_modal(app)
    modal._entry_path.delete(0, "end")
    modal._entry_path.insert(0, str(game))
    modal._entry_title.delete(0, "end")
    modal._entry_title.insert(0, "Sample VN")
    return modal


def _wait_until(app, condition, timeout=30.0):
    import time

    deadline = time.monotonic() + timeout
    while not condition() and time.monotonic() < deadline:
        app.update()
        time.sleep(0.02)


def test_add_modal_asks_before_replacing_same_name_shortcut(gui_app, tmp_path):
    from vnpatchmanager.controller_manager import ACTION_BACK, ACTION_RIGHT, ACTION_SELECT
    from vnpatchmanager.gui import dialogs

    steam_root = tmp_path / "Steam"
    path = _shortcuts(steam_root, {"0": {
        "appid": -100, "AppName": "Sample VN", "Exe": '"/home/user/other/start.exe"',
    }})
    before = path.read_bytes()
    gui_app.non_steam_manager.steam_root = steam_root
    game = _game(tmp_path)

    modal = _fill_modal(gui_app, game)
    gui_app._app_has_focus = lambda: True
    gui_app._app_focused = True
    # The replace question is an in-window dialog over the modal, answered by the pad.
    with patch.object(gui_app.non_steam_manager, "register_non_steam_game") as register:
        modal._on_register()
        asked = dialogs.open_dialogs(gui_app)
        assert len(asked) == 1 and asked[0].host is modal
        assert asked[0].title == "Replace existing shortcut?"
        assert "/home/user/other/start.exe" in asked[0].card.winfo_children()[1].cget("text")
        gui_app._handle_pad_action(ACTION_BACK)
        gui_app.update()
    assert dialogs.open_dialogs(gui_app) == []
    register.assert_not_called()
    assert path.read_bytes() == before
    assert "Nothing changed" in modal._lbl_matched_meta.cget("text")
    # Window focus belongs to the window manager (Xvfb has none); the app counts as focused.
    gui_app._app_focused = True

    with patch.object(gui_app.non_steam_manager, "register_non_steam_game", return_value=(True, "ok", 1)) as register, \
         patch.object(gui_app, "refresh_data"):
        modal._on_register()
        gui_app._handle_pad_action(ACTION_RIGHT)
        gui_app._handle_pad_action(ACTION_SELECT)  # Replace
        _wait_until(gui_app, lambda: register.called)
    register.assert_called_once_with(
        game_path=game, app_name="Sample VN", replace_same_name=True,
        replace_target=ShortcutRef("/home/user/other/start.exe", 4294967196),
    )


def test_add_modal_runs_through_the_mutation_guard(gui_app, tmp_path):
    gui_app.non_steam_manager.steam_root = tmp_path / "Steam"
    modal = _fill_modal(gui_app, _game(tmp_path))
    gui_app._mutation_in_flight = True
    try:
        with patch.object(gui_app.non_steam_manager, "register_non_steam_game") as register:
            modal._on_register()
            gui_app.update()
        register.assert_not_called()
        assert "still running" in modal._lbl_matched_meta.cget("text")
    finally:
        gui_app._mutation_in_flight = False

    started = []
    with patch.object(gui_app, "_start_mutation", side_effect=lambda task: started.append(task)), \
         patch.object(gui_app.non_steam_manager, "register_non_steam_game") as register:
        modal._on_register()
        modal._on_register()
    assert len(started) == 2  # the guard itself drops the second; each click goes through it
    register.assert_not_called()


def test_remove_runs_through_the_mutation_guard(gui_app):
    game = {"name": "Sample VN", "is_installed": True, "is_non_steam": True}
    gui_app._mutation_in_flight = True
    try:
        with patch("tkinter.messagebox.askyesno", return_value=True) as ask, \
             patch.object(gui_app.non_steam_manager, "remove_non_steam_game") as remove:
            gui_app.run_remove_non_steam("900001", game)
            gui_app.update()
        ask.assert_not_called()
        remove.assert_not_called()
    finally:
        gui_app._mutation_in_flight = False

    started = []
    with patch("tkinter.messagebox.askyesno", return_value=True), \
         patch.object(gui_app, "_start_mutation", side_effect=lambda task: started.append(task)):
        gui_app.run_remove_non_steam("900001", game)
    assert len(started) == 1
