"""A shortcut belongs to the game it starts. One that starts something else is never overwritten unasked."""

from pathlib import Path
from types import SimpleNamespace

import pytest
import vdf

from scripts import add_to_steam
from furokuya import steam_guard
from furokuya.non_steam_manager import NonSteamManager, calculate_shortcut_appid


@pytest.fixture
def steam(tmp_path, monkeypatch):
    monkeypatch.setattr(steam_guard, "is_steam_running", lambda **_kw: False)
    config = tmp_path / "Steam" / "userdata" / "10001" / "config"
    config.mkdir(parents=True)
    game = tmp_path / "Sample"
    game.mkdir()
    (game / "start.exe").write_bytes(b"MZ")
    (tmp_path / "link").symlink_to(game)
    cover = SimpleNamespace(download_cover=lambda *a, **k: None)
    manager = NonSteamManager(tmp_path / "Steam", SimpleNamespace(cache={}, catalog_state=lambda: (), get_cached_vns=dict), cover)
    return SimpleNamespace(
        config=config, game=game, exe=str(game / "start.exe"), linked=str(tmp_path / "link" / "start.exe"), manager=manager
    )


def _write(steam, *entries: tuple) -> None:
    data = {str(i): {"appid": appid, "AppName": name, "Exe": f'"{exe}"'} for i, (appid, name, exe) in enumerate(entries)}
    (steam.config / "shortcuts.vdf").write_bytes(vdf.binary_dumps({"shortcuts": data}))


def _read(steam) -> list:
    entries = vdf.binary_loads((steam.config / "shortcuts.vdf").read_bytes())["shortcuts"]
    return [(entry["AppName"], entry["Exe"].strip('"')) for entry in entries.values()]


def _own_id(steam) -> int:
    return calculate_shortcut_appid(steam.exe, "Sample VN")[0]


def test_the_same_path_wins_over_an_earlier_id_or_symlink(steam):
    others = [("Tool", "/opt/tool"), ("Linked", steam.linked)]
    _write(steam, (_own_id(steam), *others[0]), (2, *others[1]), (3, "Old title", steam.exe))
    ok, message, _ = steam.manager.register_non_steam_game(steam.game, "Sample VN")
    assert ok, message
    assert _read(steam) == [*others, ("Sample VN", steam.exe)]


def test_a_symlink_wins_over_an_earlier_id(steam):
    _write(steam, (_own_id(steam), "Tool", "/opt/tool"), (2, "Sample VN", steam.linked))
    assert steam.manager.register_non_steam_game(steam.game, "Sample VN")[0]
    assert _read(steam) == [("Tool", "/opt/tool"), ("Sample VN", steam.exe)]


def test_of_two_shortcuts_for_one_game_the_one_with_the_title_is_updated(steam):
    before = [("Sample VN (Japanese)", steam.exe), ("Sample VN", steam.exe)]
    _write(steam, *((index, *entry) for index, entry in enumerate(before, 5)))
    assert steam.manager.register_non_steam_game(steam.game, "Sample VN")[0]
    assert _read(steam) == before


def test_a_shortcut_with_only_the_id_is_shown_and_not_overwritten(steam):
    """The user pointed Furokuya's shortcut at another program in Steam; its id stayed."""
    _write(steam, (_own_id(steam), "Launcher", "/opt/launcher"))
    found = steam.manager.find_same_name_shortcuts(steam.game, "Sample VN")
    assert [(item["AppName"], item["Exe"]) for item in found] == [("Launcher", "/opt/launcher")]
    ok, message, _ = steam.manager.register_non_steam_game(steam.game, "Sample VN")
    assert not ok and "named 'Launcher' already exists" in message
    assert _read(steam) == [("Launcher", "/opt/launcher")]
    assert steam.manager.register_non_steam_game(steam.game, "Sample VN", replace_same_name=True)[0]
    assert _read(steam) == [("Sample VN", steam.exe)]


def test_the_installer_leaves_its_shortcut_alone_when_the_user_changed_it(steam, tmp_path, capsys):
    launcher = Path("/furokuya/bin/furokuya")
    own = add_to_steam.calculate_shortcut_appid(str(launcher), add_to_steam.APP_NAME)[0]
    _write(steam, (own, add_to_steam.APP_NAME, "/usr/bin/my-wrapper"))
    assert add_to_steam.register_shortcut(launcher, tmp_path, [steam.config.parent]) == 0
    assert _read(steam) == [(add_to_steam.APP_NAME, "/usr/bin/my-wrapper")]
    assert "starts /usr/bin/my-wrapper now" in capsys.readouterr().out
