"""Non-Steam shortcuts and their art go only to the active Steam account.

Two fake profiles share one Steam root. The app's Add/Remove and the
installer helper both write to the most recently logged-in account only, and
refuse (writing nothing) when the active account cannot be told apart.
"""

from pathlib import Path
from unittest.mock import MagicMock

import pytest
import vdf

from scripts import add_to_steam
from furokuya import steam_guard, steam_paths
from furokuya.non_steam_manager import NonSteamManager, calculate_shortcut_appid
from furokuya.shortcuts_vdf import load_shortcuts_vdf, write_shortcuts_vdf

ACTIVE = "10001"
OTHER = "10002"


@pytest.fixture(autouse=True)
def steam_not_running(monkeypatch):
    monkeypatch.setattr(steam_guard, "is_steam_running", lambda **_kw: False)


def _make_root(root: Path, *, with_login: bool = True) -> Path:
    (root / "steamapps").mkdir(parents=True, exist_ok=True)
    for account in (ACTIVE, OTHER):
        (root / "userdata" / account / "config").mkdir(parents=True, exist_ok=True)
    if with_login:
        users = {
            str(steam_paths.STEAM_ID64_BASE + int(ACTIVE)): {"AccountName": "usera", "MostRecent": "1"},
            str(steam_paths.STEAM_ID64_BASE + int(OTHER)): {"AccountName": "userb", "MostRecent": "0"},
        }
        login = root / "config" / "loginusers.vdf"
        login.parent.mkdir(parents=True, exist_ok=True)
        login.write_text(vdf.dumps({"users": users}, pretty=True), encoding="utf-8")
    return root


def _config(root: Path, account: str) -> Path:
    return root / "userdata" / account / "config"


def _snapshot(directory: Path) -> dict:
    return {
        str(p.relative_to(directory)): p.read_bytes()
        for p in sorted(directory.rglob("*")) if p.is_file()
    }


def _manager(root: Path) -> NonSteamManager:
    scanner = MagicMock()
    scanner.bundled_db = {}
    return NonSteamManager(steam_root=root, vndb_scanner=scanner, cover_manager=MagicMock())


def _game(tmp_path: Path) -> Path:
    game = tmp_path / "games" / "SampleVN"
    game.mkdir(parents=True)
    (game / "Sample.exe").write_bytes(b"MZ")
    return game


def _art(tmp_path: Path) -> dict:
    art_dir = tmp_path / "picked"
    art_dir.mkdir()
    (art_dir / "portrait.jpg").write_bytes(b"new portrait")
    (art_dir / "hero.jpg").write_bytes(b"new hero")
    return {"portrait": str(art_dir / "portrait.jpg"), "hero": str(art_dir / "hero.jpg")}


# ------------------------------------------------------------------ app (Add modal / remove)


def test_register_writes_only_the_active_profile(tmp_path):
    root = _make_root(tmp_path / "Steam")
    other_before = _snapshot(_config(root, OTHER))
    game = _game(tmp_path)

    ok, message, appid_32 = _manager(root).register_non_steam_game(game, "Sample VN", custom_artwork=_art(tmp_path))

    assert ok is True, message
    assert ACTIVE in message
    entries = load_shortcuts_vdf(_config(root, ACTIVE) / "shortcuts.vdf")["shortcuts"]
    assert [e["AppName"] for e in entries.values()] == ["Sample VN"]
    grid = _config(root, ACTIVE) / "grid"
    assert (grid / f"{appid_32}p.jpg").read_bytes() == b"new portrait"
    assert (grid / f"{appid_32}_hero.jpg").read_bytes() == b"new hero"
    assert _snapshot(_config(root, OTHER)) == other_before
    assert not (_config(root, OTHER) / "grid").exists()


def test_register_replaces_existing_art_in_place_without_backup(tmp_path):
    root = _make_root(tmp_path / "Steam")
    game = _game(tmp_path)
    _, appid_32 = calculate_shortcut_appid(str(game / "Sample.exe"), "Sample VN")
    grid = _config(root, ACTIVE) / "grid"
    grid.mkdir()
    (grid / f"{appid_32}p.jpg").write_bytes(b"old portrait")

    ok, message, _ = _manager(root).register_non_steam_game(game, "Sample VN", custom_artwork=_art(tmp_path))

    assert ok is True, message
    assert (grid / f"{appid_32}p.jpg").read_bytes() == b"new portrait"
    assert sorted(p.name for p in grid.iterdir()) == sorted([f"{appid_32}p.jpg", f"{appid_32}_hero.jpg"])


def test_register_without_an_active_account_writes_nothing(tmp_path):
    root = _make_root(tmp_path / "Steam", with_login=False)  # two profiles, no login record
    before = _snapshot(root)
    manager = _manager(root)

    ok, message, _ = manager.register_non_steam_game(_game(tmp_path), "Sample VN", custom_artwork=_art(tmp_path))

    assert ok is False
    assert message == NonSteamManager.NO_ACTIVE_ACCOUNT_MESSAGE
    assert _snapshot(root) == before
    assert manager.remove_non_steam_game("Sample VN", appid_32=900001) == (
        False, NonSteamManager.NO_ACTIVE_ACCOUNT_MESSAGE
    )
    assert _snapshot(root) == before


def _seed_both(root: Path, game: Path) -> int:
    exe = str(game / "Sample.exe")
    signed, appid_32 = calculate_shortcut_appid(exe, "Sample VN")
    for account in (ACTIVE, OTHER):
        write_shortcuts_vdf(
            _config(root, account) / "shortcuts.vdf",
            {"shortcuts": {"0": {"appid": signed, "AppName": "Sample VN", "Exe": f'"{exe}"'}}},
        )
        grid = _config(root, account) / "grid"
        grid.mkdir()
        (grid / f"{appid_32}p.jpg").write_bytes(b"art")
    return appid_32


def test_remove_touches_only_the_active_profile(tmp_path):
    root = _make_root(tmp_path / "Steam")
    appid_32 = _seed_both(root, _game(tmp_path))
    other_before = _snapshot(_config(root, OTHER))

    ok, message = _manager(root).remove_non_steam_game("Sample VN", appid_32=appid_32)

    assert ok is True, message
    assert load_shortcuts_vdf(_config(root, ACTIVE) / "shortcuts.vdf")["shortcuts"] == {}
    assert not (_config(root, ACTIVE) / "grid" / f"{appid_32}p.jpg").exists()
    assert _snapshot(_config(root, OTHER)) == other_before


def test_same_name_check_reads_only_the_active_profile(tmp_path):
    root = _make_root(tmp_path / "Steam")
    write_shortcuts_vdf(
        _config(root, OTHER) / "shortcuts.vdf",
        {"shortcuts": {"0": {"appid": -5, "AppName": "Sample VN", "Exe": '"/home/user/other/start.exe"'}}},
    )
    assert _manager(root).find_same_name_shortcuts(_game(tmp_path), "Sample VN") == []


# ------------------------------------------------------------------ installer helper


def _assets(tmp_path: Path) -> Path:
    assets = tmp_path / "assets"
    assets.mkdir()
    (assets / "steam_grid_portrait.jpg").write_bytes(b"furokuya portrait")
    (assets / "steam_icon.jpg").write_bytes(b"furokuya icon")
    return assets


def _native_root(home: Path, **kwargs) -> Path:
    return _make_root(home / ".local" / "share" / "Steam", **kwargs)


def test_installer_registers_and_removes_only_in_the_active_profile(furokuya_isolation, tmp_path):
    root = _native_root(furokuya_isolation.home)
    launcher = Path("/home/user/.local/share/furokuya/bin/furokuya")
    _, appid_32 = add_to_steam.calculate_shortcut_appid(str(launcher), add_to_steam.APP_NAME)
    other_before = _snapshot(_config(root, OTHER))

    assert add_to_steam.register_shortcut(launcher, _assets(tmp_path)) == 1

    entries = load_shortcuts_vdf(_config(root, ACTIVE) / "shortcuts.vdf")["shortcuts"]
    assert [e["AppName"] for e in entries.values()] == [add_to_steam.APP_NAME]
    assert (_config(root, ACTIVE) / "grid" / f"{appid_32}p.jpg").read_bytes() == b"furokuya portrait"
    assert _snapshot(_config(root, OTHER)) == other_before

    # The same shortcut in the other profile is left alone by removal too.
    write_shortcuts_vdf(
        _config(root, OTHER) / "shortcuts.vdf",
        {"shortcuts": {"0": {"AppName": add_to_steam.APP_NAME, "Exe": f'"{launcher}"'}}},
    )
    other_before = _snapshot(_config(root, OTHER))
    assert add_to_steam.remove_shortcut(launcher) == 1
    assert load_shortcuts_vdf(_config(root, ACTIVE) / "shortcuts.vdf")["shortcuts"] == {}
    assert _snapshot(_config(root, OTHER)) == other_before


def test_installer_without_an_active_account_writes_nothing(furokuya_isolation, tmp_path, capsys):
    root = _native_root(furokuya_isolation.home, with_login=False)
    before = _snapshot(root)
    launcher = Path("/home/user/.local/share/furokuya/bin/furokuya")

    assert add_to_steam.register_shortcut(launcher, _assets(tmp_path)) == 0
    assert add_to_steam.remove_shortcut(launcher) == 0

    assert _snapshot(root) == before
    out = capsys.readouterr().out
    assert out.count("Could not tell which Steam account is in use") == 2


def test_without_an_account_no_shortcut_is_found(tmp_path):
    (tmp_path / "Steam" / "userdata").mkdir(parents=True)
    assert _manager(tmp_path / "Steam").find_same_name_shortcuts(_game(tmp_path), "Sample VN") == []


def test_without_a_steam_folder_nothing_is_removed():
    ok, message = _manager(None).remove_non_steam_game("Sample VN", appid_32=5)
    assert not ok and message == "Steam installation directory not found"
