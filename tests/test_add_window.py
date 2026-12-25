"""What the Add window says about a path, before anything is asked or queued."""

import subprocess
import sys

import pytest

from tests._window import open_window
from vnpatchmanager.gui.modals import non_steam_modal


@pytest.mark.parametrize("files, refused", [
    ([], True), (["readme.txt"], True), (["setup.exe"], True), (["game.exe"], False), (["bin/game.exe"], False),
])
def test_refuses_a_folder_without_a_game_before_the_steam_question(temp_config_dir, tmp_path, monkeypatch, files, refused):
    folder = tmp_path / "Sample VN"
    folder.mkdir()
    for name in files:
        (folder / name).parent.mkdir(exist_ok=True)
        (folder / name).write_bytes(b"MZ")
    asked = []
    monkeypatch.setattr(non_steam_modal, "gate_steam_write", lambda *args, **_kw: asked.append(args))
    with open_window() as app:
        app.non_steam_manager.find_same_name_shortcuts = lambda *_a: []
        modal = non_steam_modal.show_add_non_steam_modal(app)
        modal._entry_path.insert(0, str(folder))
        modal._entry_title.insert(0, "Sample VN")
        modal._on_register()
        assert (asked == []) is refused
        said = modal._lbl_matched_meta.cget("text")
        assert ("found nothing that starts a game" in said and str(folder) in said) is refused


@pytest.mark.parametrize("name, refused", [("notes.txt", True), ("game.sh", False)])
def test_refuses_a_file_that_is_no_program(temp_config_dir, tmp_path, monkeypatch, name, refused):
    (tmp_path / name).write_bytes(b"x")
    asked = []
    monkeypatch.setattr(non_steam_modal, "gate_steam_write", lambda *args, **_kw: asked.append(args))
    with open_window() as app:
        app.non_steam_manager.find_same_name_shortcuts = lambda *_a: []
        modal = non_steam_modal.show_add_non_steam_modal(app)
        modal._entry_path.insert(0, str(tmp_path / name))
        modal._entry_title.insert(0, "Sample VN")
        modal._on_register()
        assert (asked == []) is refused


def test_a_folder_that_cannot_be_read_says_so(temp_config_dir, tmp_path):
    with open_window() as app:

        def refuse(_path):
            raise PermissionError(13, "Permission denied")

        app.non_steam_manager.find_game_executable = refuse
        modal = non_steam_modal.show_add_non_steam_modal(app)
        modal._entry_path.insert(0, str(tmp_path))
        modal._entry_title.insert(0, "Sample VN")
        modal._on_register()
        assert "cannot read" in modal._lbl_matched_meta.cget("text")


def test_the_launch_option_code_is_loaded_with_the_window():
    """Its first import on a worker thread could free Tk fonts there, which blocks the worker."""
    code = "import sys, vnpatchmanager.gui.steam_gate; print('vnpatchmanager.steam_launch_options' in sys.modules)"
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60)
    assert done.stdout.strip() == "True", done.stderr
