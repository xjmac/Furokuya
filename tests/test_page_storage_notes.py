"""The page of a game says what the user should know about the backup and the copies Furokuya left on the drive."""

import errno
import os
import threading
from pathlib import Path

import customtkinter as ctk
import pytest

from tests._games import apply, make_game as make_files, make_patch
from tests._window import APP_ID, open_window, pump, show_library
from furokuya.backup_manager import BackupManager
from furokuya.gui.views import game_detail_view


@pytest.fixture
def app(temp_config_dir, monkeypatch):
    monkeypatch.setattr(game_detail_view, "NEW_APPLY_PAUSE_MS", 0)  # a new button takes no click at first
    with open_window() as window:
        yield window


def _texts(widget) -> list:
    found = [str(widget.cget("text"))] if isinstance(widget, (ctk.CTkLabel, ctk.CTkButton)) else []
    return found + [text for child in widget.winfo_children() for text in _texts(child)]


def _explained(page) -> list:
    """Of each kind of copy: its name, its size, what it is, and where."""
    texts = _texts(page._story)
    return [texts[start:start + 4] for start in range(0, len(texts), 4)]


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
    (text,) = _texts(page._lines)
    assert "cannot read the backup" in text and page._lines.winfo_ismapped()


def test_a_page_without_notes_shows_none(app, tmp_path):
    game = make_files(tmp_path)
    BackupManager.create_backup(game, APP_ID, "Sample VN")
    page = _open(app, game)
    assert _texts(page._lines) == [] and not page._lines.winfo_ismapped()


def _kept_copy(game: Path, size: int) -> Path:
    kept = game.with_name(".SampleVN.furokuya-old-kept-20260102_030405")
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
    assert _texts(page._lines) == ["Seven older copies of this game's files take up 3.0 MB.", "What are they?"]
    assert page._lines.winfo_ismapped()
    story = _texts(page._story)

    page._btn_copies.invoke()
    app.update()
    kept, moved = _explained(page)
    assert kept[:2] == ["An earlier copy of the whole game", "3.0 MB"] and moved[:2] == ["Files moved out of the way", "21.0 KB"]
    assert "check them before you delete it" in kept[2]
    assert kept[3] == ".SampleVN.furokuya-old-kept-20260102_030405, next to the game's folder"
    assert moved[3].startswith(".furokuya-moved-aside, in the game's folder: 20260106_000000 (6.0 KB), 20260105_000000 (5.0 KB)")
    assert moved[3].endswith("and 2 older (3.0 KB)")

    assert page._btn_copies.cget("text") == "Hide"
    page._btn_copies.invoke()
    assert _texts(page._story) == story and page._btn_copies.cget("text") == "What are they?"


@pytest.mark.parametrize("finished", [True, False])
def test_the_page_explains_an_old_copy(app, tmp_path, finished):
    game = make_files(tmp_path)
    old = game.with_name(".SampleVN.furokuya-old")
    old.mkdir()
    (old / "game.exe").write_bytes(b"O" * 2048)
    if finished:
        (game / BackupManager.SWAP_MARKER_NAME).write_text("")
    page = _open(app, game)
    assert _texts(page._lines) == ["One older copy of this game's files takes up 2.0 KB.", "What is it?"]
    page._btn_copies.invoke()
    ((_title, size, text, where),) = _explained(page)
    assert size == "2.0 KB" and where == ".SampleVN.furokuya-old, next to the game's folder"
    assert ("not needed any more" in text) is finished and ("Do not delete it before" in text) is not finished


def test_the_copies_are_measured_off_the_tk_thread(app, tmp_path, monkeypatch):
    from furokuya import left_copies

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
    assert _texts(_open(app, game)._lines) == []


def test_the_kept_copy_of_an_unclear_crash_is_on_the_page_after_the_next_action(app, tmp_path):
    game = make_files(tmp_path)
    old = game.with_name(".SampleVN.furokuya-old")
    old.mkdir()
    (old / "game.exe").write_bytes(b"ANOTHER VERSION")
    assert apply(tmp_path, game, make_patch(tmp_path, {"game.exe": b"PATCH"})) is True
    page = _open(app, game)
    page._btn_copies.invoke()
    assert any(text.startswith(".SampleVN.furokuya-old-kept-") for text in _texts(page._story))
