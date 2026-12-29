"""Removing takes away exactly one shortcut: the one with the stored app id, or nothing."""

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
import vdf

from furokuya import steam_guard
from furokuya.gui.app_window import FurokuyaApp
from furokuya.non_steam_manager import NonSteamManager, calculate_shortcut_appid

A, B = "/games/a/start.exe", "/games/b/start.exe"
COMPUTED_A = calculate_shortcut_appid(A, "Sample VN")[1]


def _signed(appid: int) -> int:
    return appid - 0x100000000 if appid > 0x7FFFFFFF else appid


@pytest.fixture
def steam(tmp_path, monkeypatch):
    monkeypatch.setattr(steam_guard, "is_steam_running", lambda **_kw: False)
    root = tmp_path / "Steam"
    config = root / "userdata" / "10001" / "config"
    (config / "grid").mkdir(parents=True)
    manager = NonSteamManager(root, SimpleNamespace(cache={}, catalog_state=lambda: (), get_cached_vns=dict), SimpleNamespace())
    return SimpleNamespace(root=root, config=config, manager=manager)


def _write(steam, *entries: tuple) -> None:
    data = {str(i): {"appid": _signed(appid), "AppName": name, "Exe": f'"{exe}"'} for i, (appid, name, exe) in enumerate(entries)}
    (steam.config / "shortcuts.vdf").write_bytes(vdf.binary_dumps({"shortcuts": data}))


def _left(steam) -> list:
    entries = vdf.binary_loads((steam.config / "shortcuts.vdf").read_bytes())["shortcuts"]
    return [(entry["appid"] & 0xFFFFFFFF, entry["Exe"].strip('"')) for entry in entries.values()]


def test_a_computed_id_does_not_take_a_second_shortcut_along(steam):
    """The first was added by Furokuya; the second is a copy the user made in Steam."""
    _write(steam, (COMPUTED_A, "Sample VN", A), (77, "Sample VN", A))
    assert steam.manager.remove_non_steam_game("Sample VN", appid_32=COMPUTED_A)[0]
    assert _left(steam) == [(77, A)]


def test_a_shortcut_without_a_stored_id_is_found_by_the_computed_one(steam):
    _write(steam, (77, "Sample VN", A), (0, "Sample VN", A))
    assert steam.manager.remove_non_steam_game("Sample VN", appid_32=COMPUTED_A, exe_path=A)[0]
    assert _left(steam) == [(77, A)]


def test_the_executable_decides_between_shortcuts_that_share_an_id(steam):
    _write(steam, (77, "Sample VN", A), (77, "Other VN", B))
    (steam.config / "grid" / "77p.jpg").write_bytes(b"art of both")
    assert steam.manager.remove_non_steam_game("Other VN", appid_32=77, exe_path=B)[0]
    assert _left(steam) == [(77, A)]
    assert (steam.config / "grid" / "77p.jpg").exists(), "the other shortcut still uses it"


@pytest.mark.parametrize("key", [{"appid_32": 77}, {"appid_32": 77, "exe_path": A}, {"exe_path": A}])
def test_nothing_is_removed_when_several_match(steam, key):
    _write(steam, (77, "Sample VN", A), (77, "Sample VN (copy)", A))
    ok, message = steam.manager.remove_non_steam_game("Sample VN", **key, missing_ok=True)
    assert not ok and "2 Steam shortcuts match 'Sample VN'" in message
    assert len(_left(steam)) == 2


def test_a_known_executable_never_falls_back_to_the_id_of_older_versions(steam):
    """The shortcut was already removed in Steam; a copy of it with an id of its own stays."""
    _write(steam, (77, "Sample VN", A))
    assert steam.manager.remove_non_steam_game("Sample VN", appid_32=COMPUTED_A, exe_path=A, missing_ok=True)[0]
    assert _left(steam) == [(77, A)]


def test_a_removal_queued_by_an_older_version_still_finds_its_shortcut(steam):
    _write(steam, (77, "Sample VN", A), (78, "Other VN", B))
    steam_guard.queue_change({"kind": "remove_shortcut", "app_name": "Sample VN", "appid_32": COMPUTED_A}, steam_root=steam.root)
    handlers = steam_guard.default_handlers(steam.root, lambda: steam.manager)
    assert len(steam_guard.apply_pending_changes(steam_root=steam.root, handlers=handlers)["applied"]) == 1
    assert _left(steam) == [(78, B)]


@pytest.mark.usefixtures("steam_question_answered")
def test_the_window_names_the_executable_too(steam):
    _write(steam, (77, "Sample VN", A), (77, "Other VN", B))
    app = SimpleNamespace(
        _mutation_in_flight=False, lbl_status=MagicMock(), progress_bar=MagicMock(), refresh_data=MagicMock(),
        steam_scanner=SimpleNamespace(get_steam_root=lambda: steam.root), non_steam_manager=steam.manager,
        _stop_progress=lambda: None, run_on_main_thread=lambda fn: fn(), _start_mutation=lambda task: task(),
    )
    FurokuyaApp.run_remove_non_steam(app, "77", {"name": "Other VN", "exe_path": B})
    assert _left(steam) == [(77, A)]
