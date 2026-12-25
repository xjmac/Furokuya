"""One reader for libraryfolders.vdf: old and new files, Flatpak paths, and a bad library hides no other."""

from pathlib import Path
from types import SimpleNamespace

import pytest
import vdf

from vnpatchmanager import steam_paths
from vnpatchmanager.codec_fixer import CodecFixer
from vnpatchmanager.gui import dialogs
from vnpatchmanager.patch_execution import PatchExecutionEngine
from vnpatchmanager.steam_scanner import SteamScanner

FLATPAK = ".var/app/com.valvesoftware.Steam"
OWN = ".local/share/Steam"


def _game(library: Path, app_id: str = "900001", name: str = "Sample VN") -> Path:
    folder = library / "steamapps" / "common" / name
    folder.mkdir(parents=True)
    state = {"appid": app_id, "name": name, "installdir": name, "StateFlags": "4"}
    (library / "steamapps" / f"appmanifest_{app_id}.acf").write_text(vdf.dumps({"AppState": state}), encoding="utf-8")
    return folder


def _prefix(library: Path, app_id: str = "900001") -> Path:
    prefix = library / "steamapps" / "compatdata" / app_id / "pfx"
    prefix.mkdir(parents=True)
    (prefix / "user.reg").write_text("", encoding="utf-8")
    return prefix


def _list(root: Path, entries, section: str = "libraryfolders") -> None:
    (root / "steamapps").mkdir(parents=True, exist_ok=True)
    (root / "steamapps" / "libraryfolders.vdf").write_text(vdf.dumps({section: entries}), encoding="utf-8")


@pytest.fixture
def home(vnpm_isolation, monkeypatch):
    chosen = SimpleNamespace(home=vnpm_isolation.home, root=vnpm_isolation.home / OWN)
    monkeypatch.setattr(SteamScanner, "get_steam_root", staticmethod(lambda: chosen.root))
    return chosen


def _paths() -> list:
    return [game["path"] for game in SteamScanner.get_installed_games().values()]


def test_text_entries_are_skipped_and_one_bad_library_hides_no_other(home, tmp_path):
    good = tmp_path / "card"
    _list(home.root, {
        "contentstatsid": "123", "0": {"path": str(home.root)}, "1": {"label": "no path"}, "2": {"path": {"x": "y"}},
        "3": {"path": "relative/path"}, "4": {"path": str(tmp_path / "not mounted")}, "5": {"path": str(good)},
    })
    games = [_game(home.root), _game(good, "900002", "Other VN")]
    assert _paths() == games


def test_a_library_that_cannot_be_read_hides_no_other(home, tmp_path, monkeypatch):
    locked, good = tmp_path / "locked", tmp_path / "card"
    _list(home.root, {"0": {"path": str(home.root)}, "1": {"path": str(locked)}, "2": {"path": str(good)}})
    game = _game(good)
    real = Path.stat

    def stat(self, **kwargs):
        if locked in (self, *self.parents):
            raise PermissionError(13, "Permission denied", str(self))
        return real(self, **kwargs)

    monkeypatch.setattr(Path, "stat", stat)
    assert _paths() == [game]
    assert steam_paths.library_folders(home.root) == [home.root, good]


def test_the_older_format_names_only_the_other_libraries(home, tmp_path):
    _list(home.root, {"TimeNextStatsReport": "1", "ContentStatsID": "-5", "1": str(tmp_path / "card")}, "LibraryFolders")
    games = [_game(home.root), _game(tmp_path / "card", "900002", "Other VN")]
    assert _paths() == games


def test_the_main_library_is_scanned_without_the_file(home):
    game = _game(home.root)
    assert _paths() == [game]


@pytest.mark.parametrize("content", ["broken { {", '"other" { }', None])
def test_the_root_is_always_a_library(home, content):
    prefix = _prefix(home.root)
    if content is not None:
        (home.root / "steamapps" / "libraryfolders.vdf").write_text(content, encoding="utf-8")
    assert steam_paths.library_folders(home.root) == [home.root]
    assert CodecFixer.find_game_prefix("900001") == prefix
    assert dialogs.steam_library_dirs(home.root) == [home.root]


# ------------------------------------------------------------------ Flatpak


@pytest.fixture
def flatpak(home):
    """A Flatpak Steam in use, beside an old native one with the same game."""
    home.native, home.root = home.root, home.home / FLATPAK / OWN
    _game(home.native)
    _prefix(home.native)
    old_proton = home.native / "steamapps" / "common" / "Proton 9.0" / "proton"
    old_proton.parent.mkdir()
    old_proton.write_text("", encoding="utf-8")
    return home


@pytest.mark.parametrize("recorded", [OWN, ".steam/steam", ".steam/root", f"{FLATPAK}/{OWN}"])
def test_the_flatpaks_own_folder_is_never_the_native_one(flatpak, recorded):
    game, prefix = _game(flatpak.root), _prefix(flatpak.root)
    _list(flatpak.root, {"0": {"path": str(flatpak.home / recorded)}})
    assert _paths() == [game]
    assert CodecFixer.find_game_prefix("900001") == prefix
    assert dialogs.steam_library_dirs(flatpak.root) == [flatpak.root / "steamapps" / "common"]
    assert PatchExecutionEngine._find_proton_executable() is None


def test_a_flatpak_game_that_was_never_started_does_not_get_the_native_prefix(flatpak):
    _game(flatpak.root)
    _list(flatpak.root, {"0": {"path": str(flatpak.home / OWN)}})
    assert CodecFixer.find_game_prefix("900001") is None


def test_other_flatpak_libraries_are_found_in_its_home_or_outside(flatpak, tmp_path):
    outside, card = flatpak.home / "Games" / "Shared", tmp_path / "card"
    inside = flatpak.home / FLATPAK / "Games" / "Own"
    games = [_game(outside, "900002", "Shared"), _game(inside, "900003", "Own"), _game(card, "900004", "Card")]
    _list(flatpak.root, {
        "0": {"path": str(outside)}, "1": {"path": str(flatpak.home / "Games" / "Own")}, "2": {"path": str(card)},
    })
    assert _paths() == games
