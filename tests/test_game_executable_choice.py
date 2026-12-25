"""Which file starts a new non-Steam game: the same one every time, and the user's choice when several fit."""

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
import vdf

from vnpatchmanager import steam_guard
from vnpatchmanager.controller_manager import ACTION_BACK, ACTION_DOWN, ACTION_SELECT
from vnpatchmanager.non_steam_manager import NonSteamManager


@pytest.fixture
def steam(tmp_path, monkeypatch):
    monkeypatch.setattr(steam_guard, "is_steam_running", lambda **_kw: False)
    root = tmp_path / "Steam"
    (root / "userdata" / "10001" / "config").mkdir(parents=True)
    game = tmp_path / "Sample VN"
    game.mkdir()
    cover = SimpleNamespace(download_cover=lambda *a, **k: None)
    return SimpleNamespace(root=root, game=game, manager=NonSteamManager(root, SimpleNamespace(bundled_db={}), cover))


def _files(folder: Path, *names: str) -> None:
    folder.mkdir(exist_ok=True)
    for name in names:
        (folder / name).write_bytes(b"MZ")


@pytest.mark.parametrize("backwards", [False, True])
def test_the_order_of_the_folder_does_not_matter(steam, monkeypatch, backwards):
    _files(steam.game, "tool.exe", "Start.exe", "viewer.exe", "run.sh")
    real = Path.iterdir
    monkeypatch.setattr(Path, "iterdir", lambda self: iter(sorted(real(self), reverse=backwards)))
    assert steam.manager.find_game_executable(steam.game) == steam.game / "Start.exe"
    assert [path.name for path in steam.manager.equal_executables(steam.game)] == ["Start.exe", "tool.exe", "viewer.exe"]


def test_there_is_no_question_when_one_file_is_the_best(steam):
    _files(steam.game, "sample.exe", "tool.exe", "run.sh")
    assert steam.manager.find_game_executable(steam.game).name == "sample.exe"
    assert steam.manager.equal_executables(steam.game) == []
    assert steam.manager.equal_executables(steam.game / "tool.exe") == []


def test_an_uninstaller_in_a_subfolder_is_not_the_game(steam):
    _files(steam.game / "game", "unins000.exe", "vn.exe")
    assert steam.manager.find_game_executable(steam.game).name == "vn.exe"
    assert steam.manager.equal_executables(steam.game) == []


# ------------------------------------------------------------------ the Add window


@pytest.fixture
def window(steam, temp_config_dir):
    from vnpatchmanager.gui import VNPatchManagerApp
    from vnpatchmanager.gui.modals.non_steam_modal import show_add_non_steam_modal

    with patch.object(VNPatchManagerApp, "refresh_data"):
        app = VNPatchManagerApp()
        app.withdraw()
        app.non_steam_manager = steam.manager
        app._start_mutation = lambda task: task()
        app._app_has_focus = lambda: True
        app._app_focused = True
        modal = show_add_non_steam_modal(app)
        modal._entry_path.insert(0, str(steam.game))
        modal._entry_title.insert(0, "Sample VN")
        yield SimpleNamespace(app=app, modal=modal)
        app.destroy()


def _picker(window):
    from vnpatchmanager.gui import dialogs

    window.modal._on_register()
    return dialogs.open_dialogs(window.app)[-1]


def _exe(steam) -> str:
    data = vdf.binary_loads((steam.root / "userdata" / "10001" / "config" / "shortcuts.vdf").read_bytes())
    return data["shortcuts"]["0"]["Exe"]


def test_the_pad_can_choose_between_files_that_fit_equally(steam, window):
    _files(steam.game, "Start.exe", "tool.exe")
    picker = _picker(window)
    for _ in range(picker.index_of(steam.game / "tool.exe")):
        window.app._handle_pad_action(ACTION_DOWN)
    window.app._handle_pad_action(ACTION_SELECT)
    assert _exe(steam) == f'"{steam.game / "tool.exe"}"'


def test_no_choice_adds_nothing(steam, window):
    _files(steam.game, "Start.exe", "tool.exe")
    picker = _picker(window)
    picker.show(None)
    window.app._handle_pad_action(ACTION_BACK)
    assert not (steam.root / "userdata" / "10001" / "config" / "shortcuts.vdf").exists()
    assert "none was chosen" in window.modal._lbl_matched_meta.cget("text")


def test_the_choice_survives_the_queue(steam, window, monkeypatch):
    _files(steam.game, "Start.exe", "tool.exe")
    picker = _picker(window)
    monkeypatch.setattr(steam_guard, "is_steam_running", lambda **_kw: True)
    monkeypatch.setattr(steam_guard, "is_game_mode", lambda: True)
    picker.activate(picker.index_of(steam.game / "tool.exe"))
    assert [change["game_path"] for change in steam_guard.load_pending()] == [str(steam.game / "tool.exe")]

    monkeypatch.setattr(steam_guard, "is_steam_running", lambda **_kw: False)
    handlers = steam_guard.default_handlers(steam.root, lambda: steam.manager)
    assert len(steam_guard.apply_pending_changes(steam_root=steam.root, handlers=handlers)["applied"]) == 1
    assert _exe(steam) == f'"{steam.game / "tool.exe"}"'
