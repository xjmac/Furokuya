"""Which file starts a new non-Steam game: the same one every time, and the user's choice when several fit."""

from pathlib import Path
from types import SimpleNamespace

import pytest
import vdf

from furokuya import steam_guard, steam_paths
from furokuya.non_steam_manager import NonSteamManager


@pytest.fixture
def steam(tmp_path, monkeypatch):
    monkeypatch.setattr(steam_guard, "is_steam_running", lambda **_kw: False)
    root = tmp_path / "Steam"
    (root / "userdata" / "10001" / "config").mkdir(parents=True)
    game = tmp_path / "Sample VN"
    game.mkdir()
    cover = SimpleNamespace(download_cover=lambda *a, **k: None)
    return SimpleNamespace(root=root, game=game, manager=NonSteamManager(root, SimpleNamespace(cache={}, catalog_state=lambda: (), get_cached_vns=dict), cover))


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


def test_the_choice_survives_the_queue(steam):
    _files(steam.game, "Start.exe", "tool.exe")
    users = {"users": {str(steam_paths.STEAM_ID64_BASE + 10001): {"MostRecent": "1"}}}
    (steam.root / "config").mkdir()
    (steam.root / "config" / "loginusers.vdf").write_text(vdf.dumps(users), encoding="utf-8")
    change = {"kind": "add_shortcut", "game_path": str(steam.game / "tool.exe"), "app_name": "Sample VN"}
    steam_guard.queue_change(change, steam_root=steam.root)
    handlers = steam_guard.default_handlers(steam.root, lambda: steam.manager)
    assert len(steam_guard.apply_pending_changes(steam_root=steam.root, handlers=handlers)["applied"]) == 1
    written = (steam.root / "userdata" / "10001" / "config" / "shortcuts.vdf").read_bytes()
    assert vdf.binary_loads(written)["shortcuts"]["0"]["Exe"] == f'"{steam.game / "tool.exe"}"'
