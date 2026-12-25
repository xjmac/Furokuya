"""A patch or restore says before it starts that a drive is too full, and the user may still try."""

import errno
import subprocess
import zipfile
from collections import namedtuple
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from tests._games import APP_ID, apply, game_record, leftovers, make_game, make_patch, snapshot
from tests._window import body, open_window, pump
from vnpatchmanager import disk_space, patch_execution
from vnpatchmanager.backup_manager import BackupManager
from vnpatchmanager.disk_space import CACHE_DRIVE, GAME_DRIVE, SpaceCheck, can_hardlink
from vnpatchmanager.exceptions import NotEnoughSpaceError, PatchExtractionError
from vnpatchmanager.gui import dialogs, jobs
from vnpatchmanager.ipc_service import NOT_ENOUGH_SPACE_ERROR_CODE, VNPMClient, IPCServer, VNPMService
from vnpatchmanager.patch_execution import PatchExecutionEngine

Usage = namedtuple("Usage", "total used free")
GAME = len(b"ORIGINAL-EXE") + len(b"ORIGINAL-SCRIPT")
PATCH = b"P" * 100


@pytest.fixture
def drives(monkeypatch):
    """Sets how much is free. The game and the cache are on two drives."""
    free = SimpleNamespace(game=10**12, cache=10**12)

    def is_cache(path) -> bool:
        return "cache" in Path(path).parts

    monkeypatch.setattr(disk_space, "_device", lambda path: 2 if is_cache(path) else 1)
    monkeypatch.setattr("shutil.disk_usage", lambda path: Usage(10**13, 0, free.cache if is_cache(path) else free.game))
    return free


def _without_hardlinks():
    return patch("os.link", side_effect=OSError(errno.EPERM, "Operation not permitted"))


def _refused(call, game: Path) -> NotEnoughSpaceError:
    before = snapshot(game)
    with pytest.raises(NotEnoughSpaceError, match="Nothing was changed") as caught:
        call()
    assert snapshot(game) == before
    assert leftovers(game.parent) == []
    return caught.value


def _needs(drives, call, game: Path, needed: int) -> None:
    """``call`` is refused with one byte less than ``needed`` on the game's drive, and works with exactly that."""
    drives.game = needed - 1
    (drive,) = _refused(call, game).drives
    assert drive == {"drive": GAME_DRIVE, "needed": needed, "free": needed - 1}
    drives.game = needed
    assert call() is True


def test_the_first_patch_needs_room_for_the_backup_and_the_patch(tmp_path, drives):
    game = make_game(tmp_path)
    patch_data = make_patch(tmp_path, {"new.dat": PATCH})
    _needs(drives, lambda: apply(tmp_path, game, patch_data), game, GAME + len(PATCH))


def test_a_second_patch_needs_only_room_for_itself(tmp_path, drives):
    game = make_game(tmp_path)
    assert apply(tmp_path, game, make_patch(tmp_path / "one", {"game.exe": b"PATCH"})) is True
    patch_data = make_patch(tmp_path / "two", {"new.dat": PATCH})
    _needs(drives, lambda: apply(tmp_path, game, patch_data), game, len(PATCH))


def test_without_hardlinks_the_whole_game_is_copied(tmp_path, drives):
    game = make_game(tmp_path)
    patch_data = make_patch(tmp_path, {"new.dat": b"P"})
    with _without_hardlinks():  # one copy to work on, and the backup
        _needs(drives, lambda: apply(tmp_path, game, patch_data), game, 2 * GAME)


def test_an_installer_works_on_a_full_copy(tmp_path, drives):
    game = make_game(tmp_path)
    patch_data = make_patch(tmp_path, {"setup.exe": b"SETUP"}, [{"type": "run_proton_executable", "source": "setup.exe"}])
    drives.game = 2 * GAME - 1
    with patch.object(PatchExecutionEngine, "_run_proton", side_effect=AssertionError("started")):
        (drive,) = _refused(lambda: apply(tmp_path, game, patch_data), game).drives
    assert drive["needed"] == 2 * GAME


@pytest.mark.parametrize("full", ["game", "cache"])
def test_an_archive_is_measured_before_it_is_unpacked(tmp_path, drives, full):
    game = make_game(tmp_path)
    source = tmp_path / "patches"
    source.mkdir()
    with zipfile.ZipFile(source / "patch.zip", "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("big.dat", b"\0" * 50_000)
    actions = [{"type": "extract_archive", "source": "patch.zip", "destination": "{game_dir}"}]
    patch_data = {"steam_app_id": APP_ID, "patch_source_dir": str(source), "actions": actions}
    needed = 50_000 + (GAME if full == "game" else 0)
    setattr(drives, full, needed - 1)
    with patch.object(PatchExecutionEngine, "_write_new_file", side_effect=AssertionError("unpacked")):
        (drive,) = _refused(lambda: apply(tmp_path, game, patch_data), game).drives
    assert drive == {"drive": GAME_DRIVE if full == "game" else CACHE_DRIVE, "needed": needed, "free": needed - 1}
    setattr(drives, full, needed)
    assert apply(tmp_path, game, patch_data) is True


def test_the_patch_files_are_measured_before_they_are_copied(tmp_path, drives):
    game = make_game(tmp_path)
    patch_data = make_patch(tmp_path, {"sub/a.dat": PATCH, "sub/b.dat": PATCH, "unused.iso": b"U" * 5000}, [
        {"type": "copy_file", "source": "sub", "destination": "{game_dir}/sub"},
    ])
    drives.cache = 199
    with patch.object(patch_execution._LocalPatchSource, "copy_tree", side_effect=AssertionError("copied")):
        (drive,) = _refused(lambda: apply(tmp_path, game, patch_data), game).drives
    assert drive == {"drive": CACHE_DRIVE, "needed": 200, "free": 199}


def test_one_drive_for_both_has_to_hold_both(tmp_path, drives, monkeypatch):
    monkeypatch.setattr(disk_space, "_device", lambda _path: 1)
    drives.game = drives.cache = 100
    check = SpaceCheck(tmp_path / "game", tmp_path / "cache")
    check.require(60, 40)
    with pytest.raises(NotEnoughSpaceError) as caught:
        check.require(60, 41)
    assert [drive["needed"] for drive in caught.value.drives] == [101]


def test_a_restore_needs_room_for_the_original_files(tmp_path, drives):
    game = make_game(tmp_path)
    assert apply(tmp_path, game, make_patch(tmp_path, {"game.exe": PATCH})) is True
    _needs(drives, lambda: BackupManager.restore_backup(game), game, GAME)


def test_restore_via_steam_needs_room_only_without_hardlinks(tmp_path, drives):
    game = make_game(tmp_path)
    assert apply(tmp_path, game, make_patch(tmp_path, {"new.dat": PATCH})) is True
    drives.game = 0
    with patch.object(PatchExecutionEngine, "_spawn_steam_validate", return_value=True) as spawn:
        with _without_hardlinks():
            _refused(lambda: PatchExecutionEngine.restore_via_steam(game_record(game)), game)
        spawn.assert_not_called()
        assert PatchExecutionEngine.restore_via_steam(game_record(game)) is True


@pytest.mark.parametrize("answer", [OSError("no statvfs"), Usage(0, 0, 0)])
def test_a_drive_that_does_not_tell_is_no_reason_to_stop(tmp_path, monkeypatch, answer):
    monkeypatch.setattr("shutil.disk_usage", MagicMock(side_effect=[answer] * 20))
    game = make_game(tmp_path)
    assert apply(tmp_path, game, make_patch(tmp_path, {"game.exe": PATCH})) is True


def test_the_probe_for_hardlinks_leaves_nothing_behind(tmp_path):
    assert can_hardlink(tmp_path) is True
    with _without_hardlinks():
        assert can_hardlink(tmp_path) is False
    assert can_hardlink(tmp_path / "missing") is False
    assert list(tmp_path.iterdir()) == []


def test_the_sizes_on_a_share_come_from_its_listing(monkeypatch):
    def entry(name, size=None):
        return SimpleNamespace(name=name, is_dir=lambda: size is None, stat=lambda: SimpleNamespace(st_size=size))

    folders = {"\\\\server\\share\\vn": [entry("a.dat", 10), entry("sub")], "\\\\server\\share\\vn\\sub": [entry("b", 5)]}
    source = patch_execution._SmbPatchSource("\\\\server\\share\\vn")
    source._client = SimpleNamespace(
        scandir=folders.__getitem__, stat=lambda path: SimpleNamespace(st_size=7 if path.endswith("a.dat") else 0)
    )
    monkeypatch.setattr("vnpatchmanager.patch_repository.call_smb", lambda _s, func, *a, progress=None, **k: func(*a, **k))
    assert source.size("", "dir") == 15
    assert source.size("a.dat", "file") == 7


# ------------------------------------------------------------ the service, the daemon and the window


@pytest.fixture
def service(tmp_path):
    with patch.object(patch_execution, "PATCH_SOURCE_ROOT", tmp_path / "cache" / "patch-sources"):
        yield VNPMService()


@pytest.mark.parametrize("method", ["apply_patch", "restore_backup", "restore_via_steam"])
def test_the_service_says_what_is_missing_and_how_to_go_on(tmp_path, drives, service, method):
    game = make_game(tmp_path)
    assert apply(tmp_path, game, make_patch(tmp_path / "one", {"game.exe": PATCH})) is True
    kwargs = {"patch_data": make_patch(tmp_path / "two", {"new.dat": PATCH})} if method != "restore_backup" else {}
    kwargs["game_data"] = game_record(game)
    drives.game = 1
    call = getattr(service, method)
    with _without_hardlinks(), patch.object(PatchExecutionEngine, "_spawn_steam_validate", return_value=True):
        result = call(APP_ID, **kwargs)
        assert result["success"] is False and result["error_code"] == NOT_ENOUGH_SPACE_ERROR_CODE
        assert "the drive of the game needs about" in result["error"] and "1 B are free" in result["error"]
        assert result["drives"][0]["free"] == 1
        (action,) = result["actions"]
        assert action["method"] == method and action["params"] == {"app_id": APP_ID, "ignore_space": True}
        del action["params"]["app_id"]
        assert call(APP_ID, **kwargs, **action["params"])["success"] is True


def test_an_older_backup_that_was_confirmed_stays_confirmed(tmp_path, drives, service):
    game = make_game(tmp_path)
    assert apply(tmp_path, game, make_patch(tmp_path, {"game.exe": PATCH})) is True
    drives.game = 1
    result = service.restore_backup(APP_ID, game_data=game_record(game), allow_build_mismatch=True)
    assert result["actions"][0]["params"] == {"app_id": APP_ID, "allow_build_mismatch": True, "ignore_space": True}


@pytest.mark.parametrize("method", ["apply_patch", "restore_backup", "restore_via_steam"])
def test_the_daemon_passes_the_confirmation_on(tmp_path, method):
    fake = MagicMock()
    server = IPCServer(service=fake, socket_path=tmp_path / "vnpm.sock")
    client = VNPMClient(socket_path=tmp_path / "vnpm.sock")
    sent = []
    client.submit = lambda name, params=None, **_kwargs: sent.append((name, params))
    getattr(client, method)(APP_ID)
    getattr(client, method)(APP_ID, ignore_space=True)
    sent.append((method, {"app_id": APP_ID, "ignore_space": "yes"}))
    assert [name for name, _params in sent] == [method] * 3
    for name, params in sent:
        server._call_service(name, params, print)
    given = [call.kwargs.get("ignore_space") for call in getattr(fake, method).call_args_list]
    assert given == [None, True, None]


@pytest.mark.parametrize("go_on", [True, False])
def test_the_window_offers_to_try_anyway(tmp_path, drives, go_on):
    game = make_game(tmp_path)
    before = snapshot(game)
    record = {"name": "Sample VN", "path": str(game), "is_installed": True, "steam_app_id": APP_ID}
    with open_window() as app, patch.object(patch_execution, "PATCH_SOURCE_ROOT", tmp_path / "cache" / "sources"):
        drives.game = 1
        app.run_patch(record, make_patch(tmp_path, {"game.exe": PATCH}))
        pump(app, lambda: dialogs.open_dialogs(app) and not jobs.running(app))
        (dialog,) = dialogs.open_dialogs(app)
        assert "needs about" in body(dialog) and "can only estimate" in body(dialog)
        dialog.press("Try anyway" if go_on else "Cancel")
        pump(app, lambda: not jobs.running(app))
        assert dialogs.open_dialogs(app) == []
        if not go_on:
            assert "nothing was changed" in app.lbl_status.cget("text")
    assert (snapshot(game) == before) is not go_on
    assert (game / "game.exe").read_bytes() == (PATCH if go_on else b"ORIGINAL-EXE")


def test_innoextract_gets_as_much_time_as_7z(tmp_path):
    limits = []

    def slow(cmd, timeout):
        limits.append(timeout)
        raise subprocess.TimeoutExpired(cmd, timeout)

    with patch.object(PatchExecutionEngine, "_run_tool", slow):
        with pytest.raises(PatchExtractionError, match="innoextract timed out after 15 minutes"):
            PatchExecutionEngine._unpack_inno("innoextract", tmp_path / "setup.exe", tmp_path)
    assert limits == [900]
