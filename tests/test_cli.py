import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch, MagicMock
import pytest

from vnpatchmanager.cli import main as cli_main


def test_cli_export_licenses_logic(tmp_path):
    from vnpatchmanager.steam_scanner import SteamScanner

    raw_file = tmp_path / "raw_licenses.txt"
    raw_file.write_text("PackageID 123: AppID 900001\nPackageID 456: AppID 900002\nPackageID 789: AppID 999999\n")
    out_file = tmp_path / "out_games.txt"

    mock_games = {
        "900001": {"name": "Synthetic VN Alpha"},
        "900002": {"name": "Synthetic VN Beta"}
    }

    with patch.object(SteamScanner, "get_owned_games", return_value=mock_games):
        cli_main(["--export-licenses", str(raw_file), "-o", str(out_file)])

    assert out_file.exists()
    assert out_file.read_text(encoding="utf-8") == "Synthetic VN Alpha\nSynthetic VN Beta\n"


def test_cli_version_flag(capsys):
    with pytest.raises(SystemExit) as exc_info:
        cli_main(["--version"])
    assert exc_info.value.code == 0
    captured = capsys.readouterr()
    assert "vnpm" in captured.out or "vnpm" in captured.err


def test_cli_help_flag(capsys):
    with pytest.raises(SystemExit) as exc_info:
        cli_main(["--help"])
    assert exc_info.value.code == 0
    captured = capsys.readouterr()
    assert "Visual Novel Patch Manager" in captured.out


def test_cli_cmd_list_games(capsys):
    mock_owned = {
        "900001": {"name": "Sample VN", "path": "/fake/sample_vn", "is_installed": True},
        "900002": {"name": "Sample VN Two", "path": "", "is_installed": False},
    }
    mock_vndb = {
        "900001": {"vn_title": "Sample VN", "rating": 8.5, "is_vn": True, "has_18plus_en_patch": False},
        "900002": {"vn_title": "Sample VN Two", "rating": 9.0, "is_vn": True, "has_18plus_en_patch": True},
    }

    with patch("vnpatchmanager.steam_scanner.SteamScanner.get_owned_games", return_value=mock_owned), \
         patch("vnpatchmanager.vndb_scanner.VNDBScanner.get_cached_vns", return_value=mock_vndb), \
         patch("vnpatchmanager.patch_repository.PatchRepository.refresh_patches"), \
         patch("vnpatchmanager.patch_execution.PatchExecutionEngine.get_patch_status", return_value=True):
        cli_main(["--list"])

    captured = capsys.readouterr()
    assert "Visual Novel Library Scan" in captured.out
    assert "900001" in captured.out
    assert "Sample VN" in captured.out
    assert "900002" in captured.out
    assert "Total visual novels found: 2" in captured.out


def test_cli_cmd_sync_vndb(capsys):
    with patch("vnpatchmanager.vndb_scanner.VNDBScanner.sync_vndb_snapshot", return_value=True) as mock_sync:
        cli_main(["--sync-vndb"])
        mock_sync.assert_called_once_with(force=True)

    captured = capsys.readouterr()
    assert "VNDB snapshot sync completed successfully!" in captured.out


def test_cli_cmd_export_licenses(tmp_path):
    raw_file = tmp_path / "raw_licenses.txt"
    raw_file.write_text("123456\n")
    out_file = tmp_path / "exported.txt"

    mock_owned = {"123456": {"name": "Sample VN"}}

    with patch("vnpatchmanager.steam_scanner.SteamScanner.get_owned_games", return_value=mock_owned):
        cli_main(["--export-licenses", str(raw_file), "-o", str(out_file)])

    assert out_file.exists()
    assert "Sample VN" in out_file.read_text()


def test_package_main_delegates_to_cli():
    import vnpatchmanager.__main__
    with patch.object(sys, "argv", ["vnpatchmanager", "--version"]), \
         patch("vnpatchmanager.__main__.cli_main") as mock_cli:
        vnpatchmanager.__main__.main()
        mock_cli.assert_called_once()


def test_package_main_entrypoint():
    # With no arguments (the installed launcher and the Steam shortcut) the
    # GUI is still started through the CLI router, so it gets logging and the
    # Dark theme. The app class is the only stub.
    import vnpatchmanager.__main__

    with patch.object(sys, "argv", ["vnpatchmanager"]), \
         patch("vnpatchmanager.__main__.cli_main", wraps=cli_main) as routed, \
         patch("customtkinter.set_appearance_mode"), \
         patch("customtkinter.set_default_color_theme"), \
         patch("vnpatchmanager.gui.VNPatchManagerApp") as mock_app_class:
        mock_instance = MagicMock()
        mock_app_class.return_value = mock_instance
        vnpatchmanager.__main__.main()
        routed.assert_called_once_with([])
        mock_app_class.assert_called_once()
        mock_instance.mainloop.assert_called_once()


def test_headless_import_safety():
    """Verify that importing vnpatchmanager modules does not fail even if GUI cannot be launched."""
    import vnpatchmanager

    # In a new process: this one has imported the window long ago.
    code = (
        "import pkgutil, sys, vnpatchmanager\n"
        "assert 'tkinter' not in sys.modules and 'customtkinter' not in sys.modules, 'the window is loaded too early'\n"
        "for module in pkgutil.walk_packages(vnpatchmanager.__path__, 'vnpatchmanager.'):\n"
        "    if not module.name.endswith('__main__'): __import__(module.name)\n"
        "print(vnpatchmanager.VNPatchManagerApp.__name__, vnpatchmanager.SteamScanner.__name__)\n"
    )
    env = {key: value for key, value in os.environ.items() if key not in ("DISPLAY", "WAYLAND_DISPLAY")}
    done = subprocess.run(
        [sys.executable, "-c", code], env=env, cwd=Path(__file__).resolve().parents[1],
        capture_output=True, text=True, timeout=60,
    )
    assert (done.returncode, done.stdout.split()) == (0, ["VNPatchManagerApp", "SteamScanner"]), done.stderr
    assert hasattr(vnpatchmanager, "VNPatchManagerApp")
    assert hasattr(vnpatchmanager, "SteamScanner")
    assert hasattr(vnpatchmanager, "main")

