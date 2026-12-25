"""An installer in a patch runs in the Proton prefix Steam uses for the game, or not at all."""

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from vnpatchmanager import patch_execution
from vnpatchmanager.exceptions import ProtonExecutionError
from vnpatchmanager.patch_execution import PatchExecutionEngine
from vnpatchmanager.steam_scanner import SteamScanner

NAMES = ("STEAM_COMPAT_DATA_PATH", "WINEPREFIX", "STEAM_COMPAT_CLIENT_INSTALL_PATH", "STEAM_COMPAT_APP_ID")


@pytest.fixture
def setup(tmp_path, monkeypatch):
    root = tmp_path / "Steam"
    seen = tmp_path / "environment"
    proton = root / "steamapps" / "common" / "Proton 9.0" / "proton"
    proton.parent.mkdir(parents=True)
    proton.write_text("#!/bin/sh\n" + "".join(f'echo "${name}" >> "{seen}"\n' for name in NAMES), encoding="utf-8")
    proton.chmod(0o755)
    folder = tmp_path / "Games" / "Sample VN"
    folder.mkdir(parents=True)
    (folder / "game.exe").write_bytes(b"MZ")
    source = tmp_path / "patches"
    source.mkdir()
    (source / "installer.exe").write_bytes(b"MZ")
    chosen = SimpleNamespace(root=root)
    monkeypatch.setattr(SteamScanner, "get_steam_root", staticmethod(lambda: chosen.root))
    monkeypatch.setattr(patch_execution, "PATCH_SOURCE_ROOT", tmp_path / "cache" / "patch-sources")

    def _apply(**record):
        game = {"name": "Sample VN", "path": str(folder), "library_path": str(folder), **record}
        patch = {
            "steam_app_id": "900001",
            "patch_source_dir": str(source),
            "actions": [{"type": "run_proton_executable", "source": "installer.exe"}],
        }
        ok = PatchExecutionEngine.apply_patch(game, patch, MagicMock(config={"mode": "local"}), lambda _text: None)
        return ok, dict(zip(NAMES, seen.read_text(encoding="utf-8").splitlines()))

    return SimpleNamespace(root=root, folder=folder, seen=seen, chosen=chosen, proton=proton, apply=_apply)


@pytest.mark.parametrize("record", [
    {"shortcut_app_id": "3000000001"},  # the window
    {"shortcut_app_id": "3000000001", "steam_app_id": "3000000002"},  # two shortcuts share an id
    {"steam_app_id": "3000000001"},
])
def test_a_non_steam_game_uses_the_prefix_of_its_shortcut(setup, record):
    ok, env = setup.apply(is_non_steam=True, **record)
    prefix = setup.root / "steamapps" / "compatdata" / "3000000001"
    assert ok is True
    assert env == {
        "STEAM_COMPAT_DATA_PATH": str(prefix), "WINEPREFIX": str(prefix / "pfx"),
        "STEAM_COMPAT_CLIENT_INSTALL_PATH": str(setup.root), "STEAM_COMPAT_APP_ID": "3000000001",
    }


@pytest.mark.parametrize("record", [{}, {"steam_app_id": "../900001"}])
def test_a_non_steam_game_without_an_id_is_refused(setup, record):
    with pytest.raises(ProtonExecutionError, match="not known which Proton prefix"):
        setup.apply(is_non_steam=True, **record)
    assert not setup.seen.exists()


@pytest.mark.parametrize("non_steam", [True, False])
def test_without_a_steam_folder_the_installer_does_not_run(setup, monkeypatch, non_steam):
    setup.chosen.root = None
    monkeypatch.setattr(PatchExecutionEngine, "_find_proton_executable", staticmethod(lambda _library: setup.proton))
    before = sorted(path.name for path in setup.folder.iterdir())
    with pytest.raises(ProtonExecutionError, match="Steam folder was not found"):
        setup.apply(is_non_steam=non_steam, shortcut_app_id="3000000001")
    assert not setup.seen.exists()
    assert sorted(path.name for path in setup.folder.iterdir()) == before


@pytest.mark.parametrize("record, prefix_id", [
    ({"is_non_steam": True, "shortcut_app_id": "3000000001"}, "3000000001"),
    ({}, "900001"),
])
def test_a_game_that_was_never_started_gets_the_folder_proton_needs(setup, record, prefix_id):
    # The real Proton opens this lock before it makes the prefix, and ends when the folder is missing.
    script = setup.proton.read_text(encoding="utf-8") + ': > "$STEAM_COMPAT_DATA_PATH/pfx.lock" || exit 1\n'
    setup.proton.write_text(script, encoding="utf-8")
    ok, _env = setup.apply(**{"library_path": str(setup.root), **record})
    assert ok is True
    compatdata = setup.root / "steamapps" / "compatdata"
    assert sorted(path.relative_to(compatdata).as_posix() for path in compatdata.rglob("*")) == [
        prefix_id, f"{prefix_id}/pfx.lock",
    ]


def test_no_steam_folders_are_made_where_there_is_no_library(setup):
    setup.apply()  # the library path of this record is the game folder itself
    assert not (setup.folder / "steamapps").exists()
