"""The game page says what the user should know about the backup and the copies VNPM left on the drive."""

import errno
import os
import threading
from pathlib import Path

import pytest

from tests._games import apply, make_game as make_files, make_patch
from tests._window import APP_ID, open_window, pump, show_library
from vnpatchmanager.backup_manager import BackupManager


@pytest.fixture
def app(temp_config_dir):
    with open_window() as window:
        yield window


def _texts(widget) -> list:
    found = [str(widget.cget("text"))] if hasattr(widget, "_label") else []
    return found + [text for child in widget.winfo_children() for text in _texts(child)]


def _open(app, folder: Path):
    game = {"name": "Sample VN", "path": str(folder), "steam_app_id": APP_ID, "is_installed": True}
    game["status_info"] = app._compute_status_info(APP_ID, game)
    show_library(app, {APP_ID: game})
    page = app.open_game_detail(APP_ID, game)
    pump(app, page.storage_looked_up.is_set)
    app.update()
    return page


def test_the_page_says_that_the_backup_cannot_be_read(app, tmp_path, monkeypatch):
    game = make_files(tmp_path)
    BackupManager.create_backup(game, APP_ID, "Sample VN")
    real_listdir = os.listdir

    def listdir(path="."):
        if Path(path) == game / ".backup":
            raise OSError(errno.EIO, "Input/output error", str(path))
        return real_listdir(path)

    monkeypatch.setattr(os, "listdir", listdir)
    page = _open(app, game)
    assert any("cannot read the backup" in text for text in _texts(page._storage_notes))
    assert page._storage_notes.winfo_ismapped()


def test_a_page_without_notes_shows_none(app, tmp_path):
    game = make_files(tmp_path)
    BackupManager.create_backup(game, APP_ID, "Sample VN")
    page = _open(app, game)
    assert _texts(page._storage_notes) == []
    assert not page._storage_notes.winfo_ismapped()


def _kept_copy(game: Path, size: int) -> Path:
    kept = game.with_name(".SampleVN.vnpm-old-kept-20260102_030405")
    kept.mkdir()
    (kept / "game.exe").write_bytes(b"K" * size)
    return kept


def test_the_page_lists_moved_files_and_kept_copies_with_their_size(app, tmp_path):
    game = make_files(tmp_path)
    for index in range(1, 7):
        aside = game / BackupManager.MOVED_ASIDE_DIR_NAME / f"2026010{index}_000000" / "sub"
        aside.mkdir(parents=True)
        (aside / "mod.dat").write_bytes(b"M" * 1024 * index)
    _kept_copy(game, 3 * 1024 * 1024)
    page = _open(app, game)
    moved, kept = _texts(page._storage_notes)
    assert "20260106_000000 (6.0 KB), 20260105_000000 (5.0 KB)" in moved and "and 2 older (3.0 KB)" in moved
    assert ".vnpm-moved-aside in the game folder" in moved
    assert ".SampleVN.vnpm-old-kept-20260102_030405 (3.0 MB)" in kept and str(tmp_path) in kept
    assert "check your saves before you delete it" in kept
    assert page._storage_notes.winfo_ismapped()


@pytest.mark.parametrize("finished", [True, False])
def test_the_page_explains_an_old_copy(app, tmp_path, finished):
    game = make_files(tmp_path)
    old = game.with_name(".SampleVN.vnpm-old")
    old.mkdir()
    (old / "game.exe").write_bytes(b"O" * 2048)
    if finished:
        (game / BackupManager.SWAP_MARKER_NAME).write_text("")
    (text,) = _texts(_open(app, game)._storage_notes)
    assert ".SampleVN.vnpm-old (2.0 KB)" in text
    assert ("not needed any more" in text) is finished and ("Do not delete it before" in text) is not finished


def test_the_copies_are_measured_off_the_tk_thread(app, tmp_path, monkeypatch):
    from vnpatchmanager import left_copies

    threads = []
    monkeypatch.setattr(left_copies, "tree_size", lambda folder: threads.append(threading.current_thread()) or 1)
    game = make_files(tmp_path)
    _kept_copy(game, 1)
    _open(app, game)
    assert threads and threading.main_thread() not in threads


def test_a_folder_that_cannot_be_read_does_not_break_the_page(app, tmp_path, monkeypatch):
    game = make_files(tmp_path)
    (game / BackupManager.MOVED_ASIDE_DIR_NAME).mkdir()
    real_listdir = os.listdir

    def listdir(path="."):
        if Path(path) == game / BackupManager.MOVED_ASIDE_DIR_NAME:
            raise OSError(errno.EIO, "Input/output error", str(path))
        return real_listdir(path)

    monkeypatch.setattr(os, "listdir", listdir)
    assert _texts(_open(app, game)._storage_notes) == []


def test_the_kept_copy_of_an_unclear_crash_is_on_the_page_after_the_next_action(app, tmp_path):
    game = make_files(tmp_path)
    old = game.with_name(".SampleVN.vnpm-old")
    old.mkdir()
    (old / "game.exe").write_bytes(b"ANOTHER VERSION")
    assert apply(tmp_path, game, make_patch(tmp_path, {"game.exe": b"PATCH"})) is True
    (text,) = _texts(_open(app, game)._storage_notes)
    assert ".SampleVN.vnpm-old-kept-" in text
