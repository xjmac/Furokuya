"""A non-Steam game's folder: shared folders are refused, others confirmed once."""

from pathlib import Path
from unittest.mock import patch

import pytest
import vdf

from tests._games import apply, make_patch, snapshot
from furokuya import install_folder
from furokuya.config_manager import ConfigManager
from furokuya.ipc_service import (
    FOLDER_REFUSED_ERROR_CODE,
    FOLDER_UNCONFIRMED_ERROR_CODE,
    NOT_A_STEAM_GAME_ERROR_CODE,
    FurokuyaService,
)
from furokuya.steam_scanner import SteamScanner


def record(folder: Path, name: str = "Sample VN", exe: str = "game.exe") -> dict:
    return {
        "name": name,
        "path": folder,
        "library_path": folder,
        "exe_path": str(folder / exe),
        "is_installed": True,
        "is_non_steam": True,
    }


def reason_for(folder: Path, games: dict | None = None):
    return install_folder.refusal_reason(record(folder), games or {})


# ------------------------------------------------------------ shared folders


@pytest.mark.parametrize(
    "folder",
    [
        "/", "/home", "/usr", "/usr/bin", "/usr/share/games/vn", "/opt", "/tmp", "/etc/vn", "/var/lib/vn",
    ],
)
def test_system_folders_are_refused(folder):
    assert reason_for(Path(folder))


@pytest.mark.parametrize(
    "relative",
    ["Downloads", "Games", "steamapps/common", "pfx/drive_c", "pfx/drive_c/Program Files (x86)"],
)
def test_shared_folders_on_any_drive_are_refused(tmp_path, relative):
    assert reason_for(tmp_path / relative)


@pytest.mark.parametrize(
    "relative",
    ["", "..", "Downloads", "downloads", "Desktop", "Documents", "Games", "Pictures", "bin", ".local", ".wine"],
)
def test_home_and_its_well_known_folders_are_refused(furokuya_isolation, relative):
    assert reason_for(furokuya_isolation.home / relative)


def test_a_translated_downloads_folder_is_refused(furokuya_isolation):
    config = furokuya_isolation.home / ".config"
    config.mkdir(exist_ok=True)
    (config / "user-dirs.dirs").write_text('# comment\nXDG_DOWNLOAD_DIR="$HOME/Téléchargements"\n', encoding="utf-8")
    assert reason_for(furokuya_isolation.home / "Téléchargements")
    assert reason_for(furokuya_isolation.home / "Romans") is None


def test_a_link_to_a_shared_folder_is_refused(furokuya_isolation, tmp_path):
    downloads = furokuya_isolation.home / "Downloads"
    downloads.mkdir()
    link = tmp_path / "MyGame"
    link.symlink_to(downloads, target_is_directory=True)
    assert reason_for(link)


def test_a_drive_root_and_a_steam_library_are_refused(tmp_path, monkeypatch):
    library = tmp_path / "SteamLibrary"
    (library / "steamapps").mkdir(parents=True)
    assert "Steam library" in reason_for(library)
    drive = tmp_path / "card"
    drive.mkdir()
    monkeypatch.setattr(install_folder.os.path, "ismount", lambda path: Path(path) == drive)
    assert "drive" in reason_for(drive)


def test_a_relative_folder_is_refused():
    assert reason_for(Path("game"))


def test_a_folder_of_its_own_is_allowed_also_inside_shared_folders(furokuya_isolation, tmp_path):
    assert reason_for(furokuya_isolation.home / "Downloads" / "Sample VN") is None
    assert reason_for(furokuya_isolation.home / "Games" / "Sample VN") is None
    assert reason_for(Path("/opt/sample-vn")) is None
    # The home folder and drives of an image-based system are below /var.
    assert reason_for(Path("/var").joinpath("media", "card", "Sample VN")) is None
    assert reason_for(tmp_path / "Sample VN") is None


# ------------------------------------------------------------ folders with other games


def test_a_folder_holding_another_game_is_refused(tmp_path):
    folder = tmp_path / "vns"
    nested = {"1": record(folder), "2": record(folder / "Other VN", "Other VN")}
    assert "Other VN" in reason_for(folder, nested)
    beside = {"1": record(folder), "2": record(folder, "Other VN", exe="other.exe")}
    assert "Other VN" in reason_for(folder, beside)


def test_the_game_itself_and_games_elsewhere_do_not_count(tmp_path):
    folder = tmp_path / "vns" / "Sample VN"
    games = {
        "1": record(folder),
        "2": record(folder, "Sample VN (English)"),  # a second shortcut for the same executable
        "3": record(tmp_path / "vns" / "Sample VN 2", "Sample VN 2"),
        "4": record(tmp_path / "vns", "Launcher"),  # around this folder, not in it
        "5": {**record(folder / "old", "Deleted VN"), "is_installed": False},
        "6": {"name": "Not installed", "path": "", "is_installed": False},
    }
    assert reason_for(folder, games) is None


# ------------------------------------------------------------ the user's answer


def test_the_answer_is_remembered_across_restarts(tmp_path):
    folder = tmp_path / "Sample VN"
    folder.mkdir()
    manager = ConfigManager()
    assert not install_folder.is_confirmed(manager.config, folder)
    assert install_folder.remember_confirmed(manager, folder) is True
    again = ConfigManager()
    assert install_folder.is_confirmed(again.config, folder)
    assert not install_folder.is_confirmed(again.config, folder.parent)
    assert install_folder.remember_confirmed(again, tmp_path / "Other") is True
    assert install_folder.is_confirmed(ConfigManager().config, folder)


# ------------------------------------------------------------ the daemon


@pytest.fixture
def library(tmp_path):
    """Steam with one non-Steam shortcut. Returns (service, app id, game folder maker)."""
    steam = tmp_path / "Steam"
    (steam / "steamapps").mkdir(parents=True)
    with open(steam / "steamapps" / "libraryfolders.vdf", "w") as handle:
        vdf.dump({"libraryfolders": {}}, handle)
    shortcuts = steam / "userdata" / "1000" / "config" / "shortcuts.vdf"
    shortcuts.parent.mkdir(parents=True)

    def add_game(folder: Path) -> str:
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "game.exe").write_bytes(b"ORIGINAL-EXE")
        entry = {"AppName": "Sample VN", "Exe": f'"{folder / "game.exe"}"'}
        shortcuts.write_bytes(vdf.binary_dumps({"shortcuts": {"0": entry}}))
        (app_id,) = SteamScanner.get_installed_games()
        return app_id

    with patch.object(SteamScanner, "get_steam_root", return_value=steam):
        service = FurokuyaService()
        with patch.object(service, "_include_in_library", return_value=True), \
             patch.object(service.repo, "refresh_patches"):
            yield service, add_game


def daemon_calls(service, app_id, patch_data):
    service.repo.available_patches = {app_id: patch_data}
    return [
        service.apply_patch(app_id),
        service.restore_backup(app_id),
        service.restore_via_steam(app_id),
    ]


def assert_not_a_steam_game(result):
    """Restore via Steam never works for such a game, so it does not ask about the folder first."""
    assert result["success"] is False
    assert result["error_code"] == NOT_A_STEAM_GAME_ERROR_CODE
    assert result["validate_started"] is False
    assert "is not a Steam game" in result["error"] and "folder" not in result


def test_the_daemon_refuses_a_game_in_downloads(library, furokuya_isolation, tmp_path):
    service, add_game = library
    downloads = furokuya_isolation.home / "Downloads"
    app_id = add_game(downloads)
    (downloads / "taxes.pdf").write_bytes(b"not a game file")
    before = snapshot(downloads)

    *results, via_steam = daemon_calls(service, app_id, make_patch(tmp_path, {"game.exe": b"PATCHED"}))
    assert_not_a_steam_game(via_steam)
    for result in results:
        assert result["success"] is False
        assert result["error_code"] == FOLDER_REFUSED_ERROR_CODE
        assert result["folder"] == str(downloads)
        assert "Downloads" in result["error"]

    # A confirmation does not open a shared folder either.
    install_folder.remember_confirmed(service.config_manager, downloads)
    assert service.apply_patch(app_id)["error_code"] == FOLDER_REFUSED_ERROR_CODE
    assert snapshot(downloads) == before


def test_the_daemon_refuses_a_folder_until_the_window_confirmed_it(library, tmp_path):
    service, add_game = library
    folder = tmp_path / "vns" / "Sample VN"
    app_id = add_game(folder)
    patch_data = make_patch(tmp_path, {"game.exe": b"PATCHED"})
    before = snapshot(folder)

    *results, via_steam = daemon_calls(service, app_id, patch_data)
    assert_not_a_steam_game(via_steam)
    for result in results:
        assert result["success"] is False
        assert result["error_code"] == FOLDER_UNCONFIRMED_ERROR_CODE
        assert result["folder"] == str(folder)
    assert snapshot(folder) == before

    # The window is another process with its own settings object.
    install_folder.remember_confirmed(ConfigManager(), folder)
    assert service.apply_patch(app_id, full_backup=True)["success"] is True
    assert (folder / "game.exe").read_bytes() == b"PATCHED"
    assert service.restore_backup(app_id)["success"] is True
    assert (folder / "game.exe").read_bytes() == b"ORIGINAL-EXE"


def test_a_steam_game_needs_no_confirmation(tmp_path):
    game = tmp_path / "SampleVN"
    game.mkdir()
    (game / "game.exe").write_bytes(b"ORIGINAL-EXE")
    assert FurokuyaService()._folder_refusal({"name": "Sample VN", "path": str(game)}) is None
    assert apply(tmp_path, game, make_patch(tmp_path, {"game.exe": b"PATCHED"})) is True
