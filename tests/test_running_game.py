"""Nothing is patched or restored while the game, or a program in its folder, runs."""

import mmap
import os
import subprocess
import sys
import time

import pytest

from tests._games import (
    APP_ID,
    apply,
    flushing,
    game_record,
    leftovers,
    make_game,
    make_patch,
    snapshot,
    steam_restore,
)
from vnpatchmanager import running_game
from vnpatchmanager.backup_manager import BackupManager
from vnpatchmanager.exceptions import GameRunningError, PatchExtractionError
from vnpatchmanager.ipc_service import GAME_RUNNING_ERROR_CODE, VNPMService
from vnpatchmanager.patch_execution import PatchExecutionEngine


@pytest.fixture
def program():
    """Starts a Python program that says when it is ready; stops it afterwards."""
    started = []

    def start(code="", **kwargs):
        process = subprocess.Popen(
            [sys.executable, "-c", f"import sys, time\n{code}\nprint('ready', flush=True)\ntime.sleep(60)"],
            stdout=subprocess.PIPE,
            text=True,
            **kwargs,
        )
        started.append(process)
        assert process.stdout.readline() == "ready\n"
        return process

    yield start
    for process in started:
        process.kill()
        process.wait()
        process.stdout.close()


# ------------------------------------------------------------ finding the program


def test_finds_a_program_by_its_working_directory(tmp_path, program):
    game = make_game(tmp_path)
    assert running_game.programs_using(game) == []
    process = program(cwd=game / "data")
    comm = (running_game.PROC_ROOT / str(process.pid) / "comm").read_text().strip()
    assert running_game.programs_using(game) == [comm]
    process.kill()
    process.wait()
    assert running_game.programs_using(game) == []


def test_finds_a_program_by_an_open_file(tmp_path, program):
    game = make_game(tmp_path)
    program(f"f = open({str(game / 'game.exe')!r}, 'rb')")
    assert len(running_game.programs_using(game)) == 1


def test_finds_a_program_by_a_file_it_mapped_and_closed(tmp_path, program):
    game = make_game(tmp_path)
    (game / "game.exe").write_bytes(b"x" * mmap.PAGESIZE)
    program(
        "import mmap, os\n"
        f"fd = os.open({str(game / 'game.exe')!r}, os.O_RDONLY)\n"
        "view = mmap.mmap(fd, 0, prot=mmap.PROT_READ)\n"
        "os.close(fd)"
    )
    assert len(running_game.programs_using(game)) == 1


def test_finds_a_program_by_its_executable(tmp_path):
    game = make_game(tmp_path)
    binary = game / "game-linux"
    binary.write_bytes(open("/bin/sleep", "rb").read())
    binary.chmod(0o755)
    process = subprocess.Popen([str(binary), "60"], cwd="/")
    try:
        deadline = time.monotonic() + 5
        found = []
        while not found and time.monotonic() < deadline:
            found = running_game.programs_using(game)
        assert found == ["game-linux"]
    finally:
        process.kill()
        process.wait()


def test_a_neighbour_folder_or_vnpms_own_files_do_not_count(tmp_path, program):
    game = make_game(tmp_path)
    BackupManager.create_backup(game, APP_ID, "Sample VN")
    neighbour = tmp_path / "SampleVN 2"
    neighbour.mkdir()
    program(cwd=neighbour)
    manifest = next((game / ".backup").glob("*/manifest.json"))
    program(f"f = open({str(manifest)!r})")  # a daemon reading the backup status
    BackupManager.require_game_closed(game)


def _fake_process(proc, pid, cwd_text, cwd_real, monkeypatch):
    """A /proc entry whose cwd link reads ``cwd_text`` but leads to ``cwd_real``."""
    entry = proc / str(pid)
    (entry / "fd").mkdir(parents=True)
    (entry / "comm").write_text("game.exe\n")
    (entry / "cwd").symlink_to(cwd_real)
    real_readlink = os.readlink
    monkeypatch.setattr(
        os, "readlink", lambda p, *a, **k: cwd_text if os.fspath(p) == str(entry / "cwd") else real_readlink(p, *a, **k)
    )


@pytest.mark.parametrize("same_folder", [True, False])
def test_a_sandboxed_steam_shows_another_path_for_the_same_folder(tmp_path, monkeypatch, same_folder):
    game = make_game(tmp_path)
    other = tmp_path / "elsewhere" / "SampleVN" / "data"
    other.mkdir(parents=True)
    proc = tmp_path / "proc"
    _fake_process(
        proc, 4242, "/app/library/common/SampleVN/data", game / "data" if same_folder else other, monkeypatch
    )
    monkeypatch.setattr(running_game, "PROC_ROOT", proc)
    assert running_game.programs_using(game) == (["game.exe"] if same_folder else [])


# ------------------------------------------------------------ apply and both restores refuse


def _restore(tmp_path, game):
    return BackupManager.restore_backup(game)


def _apply(tmp_path, game):
    return apply(tmp_path, game, make_patch(tmp_path, {"game.exe": b"PATCHED"}))


def _steam(tmp_path, game):
    return steam_restore(game)


@pytest.mark.parametrize("action", [_apply, _restore, _steam])
def test_refused_before_staging_while_the_game_runs(tmp_path, program, monkeypatch, action):
    game = make_game(tmp_path)
    BackupManager.create_backup(game, APP_ID, "Sample VN")
    before = snapshot(game)
    program(cwd=game)
    monkeypatch.setattr(
        BackupManager, "make_staging_dir", staticmethod(lambda _dir: pytest.fail("staged while the game runs"))
    )
    with pytest.raises(GameRunningError, match="Close it and try again"):
        action(tmp_path, game)
    assert snapshot(game) == before


@pytest.mark.parametrize("action", [_apply, _restore, _steam])
def test_refused_before_the_swap_when_the_game_was_started_meanwhile(tmp_path, program, monkeypatch, action):
    game = make_game(tmp_path)
    BackupManager.create_backup(game, APP_ID, "Sample VN")
    before = snapshot(game)
    real_make = BackupManager.make_staging_dir

    def start_game_then_stage(install_dir):
        program(cwd=game)
        return real_make(install_dir)

    monkeypatch.setattr(BackupManager, "make_staging_dir", staticmethod(start_game_then_stage))
    with pytest.raises(GameRunningError):
        action(tmp_path, game)
    assert snapshot(game) == before
    assert leftovers(tmp_path) == []


@pytest.mark.parametrize("action", [_apply, _restore, _steam])
def test_refused_when_the_game_was_started_during_the_flush(tmp_path, program, monkeypatch, action):
    game = make_game(tmp_path)
    BackupManager.create_backup(game, APP_ID, "Sample VN")
    before = snapshot(game)
    flushing(monkeypatch, lambda: program(cwd=game))
    with pytest.raises(GameRunningError):
        action(tmp_path, game)
    assert snapshot(game) == before
    assert leftovers(tmp_path) == []


def test_service_reports_a_running_game_with_an_error_code(tmp_path, program):
    game = make_game(tmp_path)
    BackupManager.create_backup(game, APP_ID, "Sample VN")
    program(cwd=game)
    service = VNPMService()
    record = game_record(game)
    patch_data = make_patch(tmp_path, {"game.exe": b"PATCHED"})

    results = [
        service.apply_patch(APP_ID, game_data=record, patch_data=patch_data),
        service.restore_backup(APP_ID, game_data=record),
        service.restore_via_steam(APP_ID, game_data=record, patch_data=patch_data),
    ]

    for result in results:
        assert result["success"] is False
        assert result["error_code"] == GAME_RUNNING_ERROR_CODE
        assert len(result["programs"]) == 1 and result["programs"][0] in result["error"]
    assert (game / "game.exe").read_bytes() == b"ORIGINAL-EXE"


def test_a_save_written_right_before_the_swap_stops_the_apply(tmp_path, monkeypatch):
    game = make_game(tmp_path)
    (game / "savedata").mkdir()
    real_replace = BackupManager.replace_stage_backup
    real_check = PatchExecutionEngine._require_live_unchanged
    backup_done = []

    def replace(*args, **kwargs):
        real_replace(*args, **kwargs)
        backup_done.append(True)

    def check_then_save(install_dir, baseline):
        real_check(install_dir, baseline)
        if backup_done:
            (game / "savedata" / "slot.dat").write_bytes(b"progress")

    monkeypatch.setattr(BackupManager, "replace_stage_backup", staticmethod(replace))
    monkeypatch.setattr(PatchExecutionEngine, "_require_live_unchanged", staticmethod(check_then_save))
    with pytest.raises(PatchExtractionError, match="The game folder changed while VNPM was preparing its new copy.*Nothing was changed by VNPM"):
        _apply(tmp_path, game)
    assert (game / "savedata" / "slot.dat").read_bytes() == b"progress"
