"""A yes to "Replace" is for the shortcut that was shown, also when it is carried out later."""

import json
from types import SimpleNamespace
from unittest.mock import patch

import pytest
import vdf

from vnpatchmanager import steam_guard
from vnpatchmanager.non_steam_manager import NonSteamManager
from vnpatchmanager.shortcuts_vdf import ShortcutRef

SHOWN, OTHER = (5, "Sample VN", "/old/start.exe"), (6, "Sample VN", "/other/start.exe")
CHANGED = NonSteamManager.REPLACE_CHANGED_MESSAGE


@pytest.fixture
def steam(tmp_path, monkeypatch):
    monkeypatch.setattr(steam_guard, "is_steam_running", lambda **_kw: False)
    root = tmp_path / "Steam"
    config = root / "userdata" / "10001" / "config"
    config.mkdir(parents=True)
    game = tmp_path / "Sample"
    game.mkdir()
    (game / "start.exe").write_bytes(b"MZ")
    cover = SimpleNamespace(download_cover=lambda *a, **k: None)
    manager = NonSteamManager(root, SimpleNamespace(bundled_db={}), cover)
    return SimpleNamespace(root=root, config=config, game=game, exe=str(game / "start.exe"), manager=manager)


def _write(steam, *entries: tuple) -> None:
    data = {str(i): {"appid": appid, "AppName": name, "Exe": f'"{exe}"'} for i, (appid, name, exe) in enumerate(entries)}
    (steam.config / "shortcuts.vdf").write_bytes(vdf.binary_dumps({"shortcuts": data}))


def _read(steam) -> list:
    entries = vdf.binary_loads((steam.config / "shortcuts.vdf").read_bytes())["shortcuts"]
    return [(entry["appid"], entry["AppName"], entry["Exe"].strip('"')) for entry in entries.values()]


def _replaced(steam) -> tuple:
    return (5, "Sample VN", steam.exe)


def _register(steam, **kwargs):
    return steam.manager.register_non_steam_game(steam.game, "Sample VN", replace_same_name=True, **kwargs)


def _queue(steam, **fields) -> None:
    change = {"kind": "add_shortcut", "game_path": str(steam.game), "app_name": "Sample VN", "replace_same_name": True}
    steam_guard.queue_change({**change, **fields}, steam_root=steam.root)


def _apply(steam) -> dict:
    handlers = steam_guard.default_handlers(steam.root, lambda: steam.manager)
    return steam_guard.apply_pending_changes(steam_root=steam.root, handlers=handlers)


def test_only_the_shortcut_that_was_shown_is_replaced(steam):
    _write(steam, OTHER, SHOWN)
    shown = next(item["ref"] for item in steam.manager.find_same_name_shortcuts(steam.game, "Sample VN") if item["Exe"] == SHOWN[2])
    assert shown == ShortcutRef(SHOWN[2], 5)
    assert _register(steam, replace_target=shown)[0]
    assert _read(steam) == [OTHER, _replaced(steam)]


@pytest.mark.parametrize("now", [OTHER, (9, *SHOWN[1:]), (5, "Sample VN", "/moved/start.exe")], ids=["other", "id", "path"])
def test_nothing_is_replaced_when_it_is_not_the_one_that_was_shown(steam, now):
    _write(steam, now)
    assert _register(steam, replace_target=ShortcutRef(SHOWN[2], 5))[:2] == (False, CHANGED)
    assert _read(steam) == [now]


def test_a_yes_without_a_record_never_picks_one_of_several(steam):
    _write(steam, OTHER, SHOWN)
    assert _register(steam)[:2] == (False, CHANGED)
    assert _read(steam) == [OTHER, SHOWN]


# ------------------------------------------------------------------ the queue


def test_the_queue_remembers_which_one(steam):
    _write(steam, OTHER, SHOWN)
    _queue(steam, replace_exe=SHOWN[2], replace_appid_32=5)
    assert len(_apply(steam)["applied"]) == 1
    assert _read(steam) == [OTHER, _replaced(steam)]


def test_a_queued_replace_fails_when_another_shortcut_took_the_place(steam):
    _write(steam, SHOWN)
    _queue(steam, replace_exe=SHOWN[2], replace_appid_32=5)
    _write(steam, OTHER)
    assert [item["error"] for item in _apply(steam)["failed"]] == [CHANGED]
    assert _read(steam) == [OTHER]


def test_a_replace_queued_by_an_older_version_is_not_guessed(steam):
    _write(steam, OTHER)
    _queue(steam)
    path = steam_guard.pending_file()
    data = json.loads(path.read_text(encoding="utf-8"))
    for change in data["changes"]:
        del change["replace_exe"], change["replace_appid_32"]
    path.write_text(json.dumps(data), encoding="utf-8")
    failed = _apply(steam)["failed"]
    assert len(failed) == 1 and "already exists" in failed[0]["error"]
    assert _read(steam) == [OTHER]


# ------------------------------------------------------------------ the window


@pytest.fixture
def modal(steam, temp_config_dir):
    from vnpatchmanager.gui import VNPatchManagerApp
    from vnpatchmanager.gui.modals.non_steam_modal import show_add_non_steam_modal

    with patch.object(VNPatchManagerApp, "refresh_data"):
        app = VNPatchManagerApp()
        app.withdraw()
        app.non_steam_manager = steam.manager
        app._start_mutation = lambda task: task()
        modal = show_add_non_steam_modal(app)
        modal._entry_path.insert(0, str(steam.game))
        modal._entry_title.insert(0, "Sample VN")
        yield SimpleNamespace(app=app, modal=modal)
        app.destroy()


def _ask(modal):
    from vnpatchmanager.gui import dialogs

    modal.modal._on_register()
    return dialogs.open_dialogs(modal.app)[-1]


def test_the_question_shows_the_one_that_is_replaced(steam, modal):
    _write(steam, SHOWN, OTHER)
    asked = _ask(modal)
    body = asked.card.winfo_children()[1].cget("text")
    assert SHOWN[2] in body and OTHER[2] not in body and "Other shortcuts with this name stay" in body
    asked.press("Replace")
    assert _read(steam) == [_replaced(steam), OTHER]


def test_a_shortcut_that_appeared_after_the_question_is_not_replaced(steam, modal):
    _write(steam, SHOWN)
    asked = _ask(modal)
    _write(steam, OTHER)
    asked.press("Replace")
    assert _read(steam) == [OTHER]
    assert CHANGED in modal.modal._lbl_matched_meta.cget("text")


def test_game_mode_queues_the_one_that_was_shown(steam, modal, monkeypatch):
    _write(steam, SHOWN)
    asked = _ask(modal)
    monkeypatch.setattr(steam_guard, "is_steam_running", lambda **_kw: True)
    monkeypatch.setattr(steam_guard, "is_game_mode", lambda: True)
    asked.press("Replace")
    waiting = steam_guard.load_pending()
    assert [(item["replace_exe"], item["replace_appid_32"]) for item in waiting] == [(SHOWN[2], 5)]
