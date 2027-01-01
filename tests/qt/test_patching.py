"""Patching, restoring and playing from the button to the result, on real files in a small game folder."""

import subprocess
import sys
import threading
from unittest.mock import MagicMock, patch

import pytest
from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QKeyEvent

from furokuya import install_folder, luna, steam_guard, steam_play
from furokuya.backup_choice import ASK, NON_STEAM_KEY, STEAM_KEY
from furokuya.backup_manager import BackupManager
from furokuya.config_manager import ConfigManager
from furokuya.controller_manager import ACTION_BACK, ACTION_DOWN, ACTION_RIGHT, ACTION_SELECT, ACTION_UP
from furokuya.exceptions import SteamStartError
from furokuya.ipc_service import BUILD_MISMATCH_ERROR_CODE, GAME_RUNNING_ERROR_CODE, NOT_ENOUGH_SPACE_ERROR_CODE
from furokuya.patch_execution import STEAM_VALIDATE_STARTED_MESSAGE, PatchExecutionEngine
from furokuya.qt import how_it_runs, jobs, luna_state, patch_question
from furokuya.qt.action_state import BUSY_MESSAGE, LAUNCHING_MESSAGE
from furokuya.qt.how_it_runs import Running
from furokuya.qt.luna_state import LunaState
from furokuya.qt.theme import COLOR_ERROR, COLOR_SUCCESS, COLOR_WARNING
from tests._games import (
    APP_ID,
    apply,
    cut_off_between_the_renames,
    game_record,
    leftovers,
    make_game,
    make_patch,
    make_steam_game,
    snapshot,
    write_app_manifest,
)
from tests.qt.helpers import click, find, wait_until

PATCHED, ORIGINAL = b"PATCHED", b"ORIGINAL-EXE"


@pytest.fixture
def host(empty, monkeypatch):
    monkeypatch.setattr(how_it_runs, "read", lambda *_args: Running())
    monkeypatch.setattr(luna_state, "read", lambda *_args: LunaState(False, False, True, ""))
    host = empty.host
    monkeypatch.setattr(host.vndb_scanner, "details_outdated", lambda _vn: False)
    monkeypatch.setattr(host.vndb_scanner, "stored_details", lambda _vn: {})
    monkeypatch.setattr(host.non_steam_manager, "is_hidden_in_steam", lambda _game: None)
    host.config_manager.config["local_path"] = "/home/deck/patches"
    host.box = empty
    return host


def steam(folder, **more):
    return {"name": "Sample VN", "path": str(folder), "steam_app_id": APP_ID, "is_installed": True, **more}


def non_steam(folder):
    return {"name": "Sample VN", "path": folder, "library_path": folder, "exe_path": str(folder / "game.exe"),
            "is_installed": True, "is_non_steam": True}


def the_patch(tmp_path):
    return make_patch(tmp_path, {"game.exe": PATCHED})


def shown(host, folder, patch_data=None):
    """The page of this game in a library of one, with the status its files really have."""
    game = steam(folder, vndb={})
    if patch_data:
        host.repo.available_patches[APP_ID] = patch_data
    game["status_info"] = host.library.compute_status(APP_ID, game)
    host.library.populate({APP_ID: game})
    host.library.press_card(APP_ID)
    page = host.game_page
    wait_until(lambda: page._luna.can_switch)
    page._ready_at.clear()
    page._no_clicks_until = 0.0
    return page


def ended(host):
    wait_until(lambda: not jobs.running(host))


def dialog(host):
    wait_until(lambda: host.dialogs.top() is not None)
    assert len(host._open_overlays) == 1
    return host.dialogs.top()


def no_dialog(host):
    return host.dialogs.top() is None


def footer(host):
    return host.lbl_status.cget("text")


def press(host, *actions):
    for action in actions:
        host._handle_controller_action(action)


def exe(folder):
    return (folder / "game.exe").read_bytes()


# ---- from the button to the files and back


def test_apply_asks_for_the_backup_patches_and_restore_brings_the_game_back(host, tmp_path):
    folder = make_game(tmp_path)
    before = snapshot(folder)
    page = shown(host, folder, the_patch(tmp_path))
    assert host._all_supported_games[APP_ID]["status_info"]["status_word"] == "Ready"
    page._apply()
    asked = dialog(host)
    assert asked.title == "Save a backup first?"
    assert snapshot(folder) == before
    wait_until(lambda: find(host.box, "dialogButton3").width() > 40)
    click(find(host.box, "dialogButton3"))  # Full backup
    ended(host)
    assert exe(folder) == PATCHED and no_dialog(host)
    # The game is looked at again, and the page and the library show it.
    wait_until(lambda: not host._rescan_pending)
    assert host._patch_run is None and page.run is None
    assert host._all_supported_games[APP_ID]["status_info"]["status_word"] == "Patched"
    assert page.status_info["has_clean_backup"] is True
    assert footer(host) == "Patched Sample VN."

    host.run_rollback(page.game_data)
    ended(host)
    assert exe(folder) == ORIGINAL
    assert footer(host) == "Restored the original files of Sample VN from the backup."
    assert host.lbl_status.cget("text_color") == COLOR_SUCCESS
    wait_until(lambda: not host._rescan_pending)
    assert host._all_supported_games[APP_ID]["status_info"]["status_word"] == "Ready"


def test_the_page_hears_how_far_a_real_patch_is(host, tmp_path, monkeypatch):
    folder = make_game(tmp_path)
    page = shown(host, folder, the_patch(tmp_path))
    seen = []
    real = page.patch_moved_on
    monkeypatch.setattr(page, "patch_moved_on", lambda: (seen.append((page.run.step, page.run.total)), real()))
    host.run_patch(page.game_data, host.repo.available_patches[APP_ID], backup="full")
    assert page.run is host._patch_run and page.run.saves_backup
    ended(host)
    assert {step for step, _total in seen} >= {1, 2, 3, 4} and any(total for _step, total in seen)


def test_a_failed_patch_leaves_the_game_as_it_was_and_the_page_says_why(host, tmp_path, monkeypatch):
    folder = make_game(tmp_path)
    page = shown(host, folder, the_patch(tmp_path))
    before = snapshot(folder)
    monkeypatch.setattr(PatchExecutionEngine, "apply_patch", MagicMock(side_effect=OSError("Disk full")))
    read = MagicMock(side_effect=host.library.compute_status)
    monkeypatch.setattr(host.library, "compute_status", read)
    host.run_patch(page.game_data, host.repo.available_patches[APP_ID], backup="none")
    ended(host)
    wait_until(lambda: not host._rescan_pending)
    assert read.call_count == 1  # it may have changed something before it failed
    assert snapshot(folder) == before and no_dialog(host)
    assert host._patch_result is not None and "Disk full" in host._patch_result.problem
    assert [button.text for button in page.strip_says()[3]][:2] == ["Try again", "Show details"]


# ---- questions and refusals


def test_the_folder_is_asked_once_and_then_patched(host, tmp_path):
    folder, patch_data = make_game(tmp_path), the_patch(tmp_path)
    host.run_patch(non_steam(folder), patch_data, backup="full")
    asked = dialog(host)
    assert asked.title == "Is this the game's folder?" and str(folder) in asked.body and "Sample VN" in asked.body
    assert footer(host) == "Is this the folder of Sample VN?"
    press(host, ACTION_SELECT)  # Cancel has the focus
    assert no_dialog(host) and footer(host) == "Sample VN: folder not confirmed, nothing was changed."
    assert exe(folder) == ORIGINAL and not install_folder.is_confirmed(ConfigManager().config, folder)

    host.run_patch(non_steam(folder), patch_data, backup="full")
    dialog(host)
    press(host, ACTION_RIGHT, ACTION_SELECT)
    ended(host)
    assert exe(folder) == PATCHED and footer(host) == "Patched Sample VN."
    assert install_folder.is_confirmed(ConfigManager().config, folder)
    host._rescan_pending = False
    host.run_rollback(non_steam(folder))
    ended(host)
    assert no_dialog(host) and exe(folder) == ORIGINAL


def test_a_shared_folder_is_refused_without_a_question(host, furokuya_isolation, tmp_path):
    downloads = furokuya_isolation.home / "Downloads"
    downloads.mkdir()
    (downloads / "game.exe").write_bytes(ORIGINAL)
    host.run_patch(non_steam(downloads), the_patch(tmp_path))
    told = dialog(host)
    assert told.title == "This folder is shared" and told.button_texts() == ["OK"] and "Downloads" in told.body
    assert exe(downloads) == ORIGINAL


@pytest.mark.parametrize("action", ["patch", "restore", "steam restore"])
def test_a_running_game_is_left_alone(host, tmp_path, action):
    folder = make_game(tmp_path)
    BackupManager.create_backup(folder, APP_ID, "Sample VN")
    process = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], cwd=folder)
    try:
        if action == "patch":
            host.run_patch(steam(folder), the_patch(tmp_path))
        elif action == "restore":
            host.run_rollback(steam(folder))
        else:
            host.run_steam_restore(steam(folder), app_id=APP_ID)
        told = dialog(host)
    finally:
        process.kill()
        process.wait()
    assert told.title == "Close the game first" and "running" in told.body
    assert not jobs.busy(host)
    press(host, ACTION_BACK)
    ended(host)
    assert no_dialog(host) and footer(host) == "Sample VN: nothing was changed."
    assert host._patch_run is None and exe(folder) == ORIGINAL


@pytest.mark.parametrize("go_on", [True, False])
def test_too_little_space_may_be_tried_anyway(host, tmp_path, go_on):
    folder = make_game(tmp_path)
    refusal = {"success": False, "error_code": NOT_ENOUGH_SPACE_ERROR_CODE, "error": "It needs about 2 GB.",
               "actions": [{"label": "Try anyway", "confirm": "Furokuya can only estimate.",
                            "params": {"app_id": APP_ID, "allow_low_space": True}}]}
    answers = [refusal, {"success": True, "logs": []}]
    host.service.apply_patch = MagicMock(side_effect=answers)
    host.run_patch(steam(folder), the_patch(tmp_path), backup="full")
    asked = dialog(host)
    assert asked.title == "Not enough free space" and asked.body.endswith("Furokuya can only estimate.")
    asked.press("Try anyway" if go_on else "Cancel")
    ended(host)
    if go_on:
        assert host.service.apply_patch.call_args.kwargs["allow_low_space"] is True
        assert host.service.apply_patch.call_args.kwargs["backup"] == "full"
        assert "app_id" not in host.service.apply_patch.call_args.kwargs
    else:
        assert host.service.apply_patch.call_count == 1 and footer(host) == "Sample VN: nothing was changed."


@pytest.mark.parametrize("own, first", [(False, "No backup"), (True, "Light backup")])
def test_the_backup_question_starts_on_what_is_suggested(host, tmp_path, own, first):
    folder = make_game(tmp_path)
    if own:
        install_folder.remember_confirmed(host.config_manager, folder)
    host.run_patch(non_steam(folder) if own else steam(folder), the_patch(tmp_path))
    asked = dialog(host)
    assert asked.button_texts() == ["Cancel", "No backup", "Light backup", "Full backup"]
    assert asked.button_texts()[asked.focus_index] == first
    assert asked.toggle_value()["below"] == ("For games not from Steam" if own else "For games from Steam")
    assert footer(host) == "Save a backup of Sample VN first?"
    press(host, ACTION_SELECT)
    ended(host)
    assert exe(folder) == PATCHED and (folder / ".backup").exists() is own
    config = ConfigManager().config
    assert (config[STEAM_KEY], config[NON_STEAM_KEY]) == (ASK, ASK)


def test_dont_ask_again_is_one_press_up_and_is_remembered(host, tmp_path):
    folder = make_game(tmp_path)
    host.run_patch(steam(folder), the_patch(tmp_path))
    asked = dialog(host)
    press(host, ACTION_UP)
    assert [row["action"] for row in asked._hint_values()] == ["Turn on or off", "Cancel"]
    assert asked.toggle_value()["focused"] and not any(row["focused"] for row in asked._buttons())
    press(host, ACTION_RIGHT)  # nothing beside the switch
    press(host, ACTION_SELECT)
    assert asked.toggle_value()["on"] is True and exe(folder) == ORIGINAL
    press(host, ACTION_DOWN, ACTION_SELECT)
    ended(host)
    assert exe(folder) == PATCHED
    assert (ConfigManager().config[STEAM_KEY], ConfigManager().config[NON_STEAM_KEY]) == ("none", ASK)


def test_the_switch_can_be_clicked_and_cancel_remembers_nothing(host, tmp_path):
    folder = make_game(tmp_path)
    host.run_patch(steam(folder), the_patch(tmp_path))
    asked = dialog(host)
    switch = find(host.box, "dialogToggle")
    wait_until(lambda: switch.isVisible() and switch.height() >= 44)
    click(switch)
    assert asked.remember is True
    press(host, ACTION_BACK)
    ended(host)
    assert no_dialog(host) and footer(host) == "Sample VN: nothing was changed."
    assert exe(folder) == ORIGINAL and ConfigManager().config[STEAM_KEY] == ASK


@pytest.mark.parametrize("width, height", [(1280, 800), (1000, 610)])
def test_the_backup_question_fits(host, tmp_path, width, height):
    from tests.qt.helpers import resize

    resize(host.box, width, height)
    host.run_patch(steam(make_game(tmp_path)), the_patch(tmp_path))
    dialog(host)
    switch, button, card = (find(host.box, name) for name in ("dialogToggle", "dialogButton0", "dialogCard"))
    wait_until(lambda: button.width() > 40 and card.height() > 100)
    top, low = card.mapToScene(card.boundingRect().topLeft()).y(), card.mapToScene(card.boundingRect().bottomLeft()).y()
    assert top >= 0 and low <= height - 40
    here, there = switch.mapToScene(switch.boundingRect().bottomRight()), button.mapToScene(button.boundingRect().topLeft())
    assert here.y() < low and (here.x() < there.x() or here.y() < there.y())


# ---- the choice after an update


def mismatch(*_args, **kwargs):
    from furokuya.exceptions import BackupBuildMismatchError

    if kwargs.get("allow_build_mismatch"):
        return True
    raise BackupBuildMismatchError("Steam updated this game", "111", "222")


def test_an_older_backup_offers_steam_first(host, tmp_path):
    folder = make_game(tmp_path)
    with patch.object(PatchExecutionEngine, "rollback_patch", side_effect=mismatch) as rollback, \
            patch.object(host, "run_steam_restore") as restore:
        host.run_rollback(steam(folder))
        asked = dialog(host)
        assert asked.title == "Backup is from an older version"
        assert "backup build 111, installed build 222" in asked.body
        assert footer(host) == "Restore of Sample VN stopped: the backup is from an older Steam build."
        asked.press("Restore via Steam")
    assert rollback.call_count == 1
    restore.assert_called_once_with(steam(folder))


@pytest.mark.parametrize("sure", [True, False])
def test_an_older_backup_is_restored_only_after_a_second_yes(host, tmp_path, sure):
    folder = make_game(tmp_path)
    with patch.object(PatchExecutionEngine, "rollback_patch", side_effect=mismatch) as rollback:
        host.run_rollback(steam(folder))
        dialog(host).press("Restore older backup…")
        again = dialog(host)
        assert again.title == "Restore older backup anyway?" and again.button_texts()[again.focus_index] == "Cancel"
        again.press("Restore anyway" if sure else "Cancel")
        ended(host)
    assert [call.kwargs["allow_build_mismatch"] for call in rollback.call_args_list] == [False, True][:1 + sure]
    assert host._rescan_pending is sure and no_dialog(host)


@pytest.mark.parametrize("cancel", ["Cancel", None])
def test_no_answer_to_the_older_backup_restores_nothing(host, tmp_path, cancel):
    folder = make_game(tmp_path)
    before = snapshot(folder)
    with patch.object(PatchExecutionEngine, "rollback_patch", side_effect=mismatch) as rollback, \
            patch.object(host, "run_steam_restore") as restore:
        host.run_rollback(steam(folder))
        asked = dialog(host)
        asked.press(cancel) if cancel else press(host, ACTION_BACK)
        ended(host)
    assert rollback.call_count == 1 and not restore.called and no_dialog(host)
    assert snapshot(folder) == before and not host._rescan_pending


def test_a_yes_is_kept_when_the_next_question_comes(host, tmp_path):
    """First the older backup, then too little space: the second start has both answers, and nothing is asked again."""
    folder, asked_for = make_game(tmp_path), []

    def restore_backup(_app_id, **given):
        asked_for.append({key: given[key] for key in ("allow_build_mismatch", "ignore_free_space") if given.get(key)})
        if not given["allow_build_mismatch"]:
            return {"success": False, "error_code": BUILD_MISMATCH_ERROR_CODE, "logs": []}
        if not given.get("ignore_free_space"):
            return {"success": False, "error_code": NOT_ENOUGH_SPACE_ERROR_CODE, "error": "It needs about 2 GB.", "logs": [],
                    "actions": [{"label": "Try anyway", "confirm": "Try?", "params": {"app_id": APP_ID, "ignore_free_space": True}}]}
        return {"success": True, "logs": []}

    host.service.restore_backup = restore_backup
    host.run_rollback(steam(folder))
    dialog(host).press("Restore older backup…")
    dialog(host).press("Restore anyway")
    dialog(host).press("Try anyway")
    ended(host)
    assert asked_for == [{}, {"allow_build_mismatch": True}, {"allow_build_mismatch": True, "ignore_free_space": True}]
    assert no_dialog(host)


def test_the_answer_may_start_the_next_job_at_once(host, tmp_path):
    folder = make_game(tmp_path)
    host.service.restore_backup = MagicMock(
        return_value={"success": False, "error_code": BUILD_MISMATCH_ERROR_CODE, "logs": []})
    host.service.restore_via_steam = MagicMock(return_value={"success": True, "logs": []})
    host.run_rollback(steam(folder))
    dialog(host).press("Restore via Steam")
    wait_until(lambda: "Steam is restoring" in footer(host))
    assert host.service.restore_via_steam.call_count == 1


# ---- results


def test_files_a_restore_moved_are_named(host, tmp_path):
    folder = make_game(tmp_path)
    (folder / "config.ini").write_bytes(b"volume=50")
    host.run_patch(steam(folder), the_patch(tmp_path), backup="full")
    ended(host)
    assert no_dialog(host)
    (folder / "config.ini").write_bytes(b"volume=80")
    host._rescan_pending = False
    host.run_rollback(steam(folder))
    told = dialog(host)
    assert told.title == "Please note" and "config.ini" in told.body and ".furokuya-moved-aside/" in told.body
    ended(host)
    assert footer(host).startswith("Restored the original files")


def test_restore_via_steam_removes_the_patch_and_names_what_it_moved(host, tmp_path):
    folder = make_game(tmp_path)
    host.run_patch(steam(folder), make_patch(tmp_path, {"game.exe": PATCHED, "extra.xp3": b"NEW"}), backup="full")
    ended(host)
    assert (folder / "extra.xp3").exists()
    (folder / "notes.txt").write_bytes(b"my notes")
    host._rescan_pending = False
    with patch.object(PatchExecutionEngine, "_spawn_steam_validate", return_value=True):
        host.run_steam_restore(steam(folder), app_id=APP_ID)
        told = dialog(host)
        ended(host)
    assert "notes.txt" in told.body and not (folder / "extra.xp3").exists()
    assert footer(host) == "Steam is restoring the original files of Sample VN."


def test_restore_via_steam_names_the_game_and_the_patch_of_its_page(host, tmp_path, monkeypatch):
    patch_data, asked = the_patch(tmp_path), MagicMock(side_effect=OSError("enough"))
    host.repo.available_patches[APP_ID] = patch_data
    monkeypatch.setattr(host.service, "restore_via_steam", asked)
    host.run_steam_restore({**steam(make_game(tmp_path)), "steam_app_id": None}, app_id=APP_ID)
    ended(host)
    assert asked.call_args.args == (APP_ID,) and asked.call_args.kwargs["patch_data"] is patch_data
    assert asked.call_args.kwargs["game_data"]["steam_app_id"] == APP_ID


@pytest.mark.parametrize("logs, warns", [
    ([STEAM_VALIDATE_STARTED_MESSAGE, "Some patch files may still be there: data.xp3."], True),
    (["Patch files were removed, but Steam could not be started."], False),
])
def test_a_steam_restore_with_leftovers_is_a_warning_and_without_steam_a_failure(host, tmp_path, logs, warns):
    host.service.restore_via_steam = MagicMock(return_value={"success": False, "logs": logs})
    host.run_steam_restore(steam(make_game(tmp_path)), app_id=APP_ID)
    ended(host)
    if warns:
        assert no_dialog(host) and "Steam is restoring Sample VN, with a warning" in footer(host)
        assert host.lbl_status.cget("text_color") == COLOR_WARNING
    else:
        assert dialog(host).title == "Steam Restore Failed" and footer(host).startswith("Steam Restore Failed: Patch files")
        assert host.lbl_status.cget("text_color") == COLOR_ERROR


def test_a_backup_of_patched_files_is_not_called_the_original(host, tmp_path):
    host.service.restore_backup = MagicMock(return_value={"success": True, "warning": True, "logs": []})
    host.run_rollback(steam(make_game(tmp_path)))
    ended(host)
    assert footer(host) == "Restored the backup of Sample VN, which already held patched files."
    assert host.lbl_status.cget("text_color") == COLOR_WARNING


@pytest.mark.parametrize("action, title", [
    ("run_patch", "Patch Failed"), ("run_rollback", "Rollback Failed"), ("run_steam_restore", "Steam Restore Failed")])
def test_a_failure_without_its_page_is_a_dialog_and_names_the_log(host, tmp_path, monkeypatch, action, title):
    failure = MagicMock(return_value={"success": False, "error": "Disk full", "logs": []})
    host.service.apply_patch = host.service.restore_backup = host.service.restore_via_steam = failure
    monkeypatch.setattr(host, "_stdout_is_tty", lambda: False)
    getattr(host, action)(steam(make_game(tmp_path)), *([{"steam_app_id": APP_ID}] if action == "run_patch" else []))
    told = dialog(host)
    assert told.title == title and told.body == "Disk full" and told.level == "error"
    assert footer(host) == f"{title}: Disk full. See ~/.local/share/furokuya/furokuya.log."
    ended(host)


def test_in_a_terminal_the_line_leads_there(host, tmp_path, monkeypatch):
    host.service.apply_patch = MagicMock(side_effect=RuntimeError("Failed patch"))
    monkeypatch.setattr(host, "_stdout_is_tty", lambda: True)
    host.run_patch(steam(make_game(tmp_path)), {"steam_app_id": APP_ID}, backup="full")
    assert "Failed patch" in dialog(host).body
    assert footer(host).endswith("Failed patch. Check the terminal.")
    ended(host)


@pytest.mark.parametrize("action", ["run_patch", "run_rollback", "run_steam_restore"])
def test_a_game_that_is_not_installed_starts_nothing(host, tmp_path, action):
    for name in ("apply_patch", "restore_backup", "restore_via_steam"):
        setattr(host.service, name, MagicMock())
    getattr(host, action)(steam(tmp_path / "gone"), *([None] if action == "run_patch" else []))
    assert dialog(host).title == "Game not installed" and not jobs.busy(host)
    for name in ("apply_patch", "restore_backup", "restore_via_steam"):
        getattr(host.service, name).assert_not_called()


@pytest.mark.parametrize("action", ["run_patch", "run_rollback", "run_steam_restore"])
def test_a_game_a_crash_left_without_its_folder_is_put_back(host, tmp_path, action):
    folder = make_game(tmp_path)
    host.run_patch(steam(folder), the_patch(tmp_path), backup="full")
    ended(host)
    host._rescan_pending = False
    cut_off_between_the_renames(folder)
    with patch.object(PatchExecutionEngine, "_spawn_steam_validate", return_value=True):
        getattr(host, action)(steam(folder), *([the_patch(tmp_path / "two")] if action == "run_patch" else []))
        assert no_dialog(host)
        ended(host)
    assert folder.is_dir() and leftovers(tmp_path) == [] and "installed" not in footer(host)


# ---- one thing at a time


def test_a_second_action_waits_until_the_first_result_is_shown(host, tmp_path):
    folder, go_on = make_game(tmp_path), threading.Event()
    host.service.apply_patch = MagicMock(side_effect=lambda *_a, **_k: go_on.wait(20) and {"success": True, "logs": []})
    host.service.restore_backup = MagicMock()
    host.run_patch(steam(folder), {"steam_app_id": APP_ID})
    for second in (lambda: host.run_patch(steam(folder), {}), lambda: host.run_rollback(steam(folder)),
                   lambda: host.run_steam_restore(steam(folder)), lambda: host.run_play(APP_ID, steam(folder)),
                   lambda: host.run_luna_launch(APP_ID, steam(folder))):
        host.lbl_status.configure(text="")
        second()
        assert footer(host) == BUSY_MESSAGE
    assert not host._game_starting and host.service.apply_patch.call_count == 1
    go_on.set()
    ended(host)
    host.service.restore_backup.assert_not_called()
    assert footer(host) == "Patched Sample VN." and host._rescan_pending
    host.run_patch(steam(folder), {})  # until the game was looked at again
    assert host.service.apply_patch.call_count == 1


def test_a_job_never_starts_beside_another(host):
    """Also when a caller did not look first."""
    ran, go_on = [], threading.Event()
    host._start_mutation(lambda: (ran.append(1), go_on.wait(20)))
    host._start_mutation(lambda: ran.append(2))
    assert footer(host) == BUSY_MESSAGE
    go_on.set()
    ended(host)
    host._close_requested = True
    host._start_mutation(lambda: ran.append(3))
    assert footer(host) == jobs.CLOSING_MESSAGE and not jobs.busy(host) and ran == [1]


def test_a_question_is_answered_once(host):
    answers = []
    asked = host.dialogs.confirm("Sure?", "", answers.append)
    asked.choose(True)
    asked.choose(True)
    assert answers == [True]


def test_apply_in_the_library_says_what_runs_and_opens_nothing(host, tmp_path):
    folder, go_on = make_game(tmp_path), threading.Event()
    shown(host, folder, the_patch(tmp_path))
    host.pages.closeGame()
    game = host._all_supported_games[APP_ID]
    host._start_mutation(lambda: go_on.wait(20))
    host.library.run_card(APP_ID, game, "Apply patch")
    assert footer(host) == BUSY_MESSAGE and host._game_page is None and no_dialog(host)
    go_on.set()
    ended(host)
    host.library.run_card(APP_ID, game, "Apply patch")
    assert dialog(host).title == "Apply patch" and not jobs.busy(host)


def test_a_click_behind_a_question_does_nothing(host, tmp_path):
    folder = make_game(tmp_path)
    page = shown(host, folder, the_patch(tmp_path))
    page.confirm_primary()
    host.service.apply_patch = MagicMock()
    page.clicked("Apply patch", 0.0, 0.0)
    assert not jobs.busy(host) and dialog(host).title == "Apply patch"
    dialog(host).press("Cancel")
    host.service.apply_patch.assert_not_called()


def test_a_held_key_does_not_answer_the_question_it_opened(host):
    def enter(again):
        host._input.filter(host._window, QKeyEvent(
            QEvent.Type.KeyPress, Qt.Key.Key_Return, Qt.KeyboardModifier.NoModifier, "\r", again))

    with patch.object(host, "_handle_controller_action") as acted:
        enter(True)
        assert not acted.called
        enter(False)
        assert acted.call_count == 1


def test_leaving_the_page_does_not_stop_the_patch(host, tmp_path):
    folder, go_on = make_game(tmp_path), threading.Event()
    real = host.service.apply_patch

    def slow(*args, **kwargs):
        assert go_on.wait(20)
        return real(*args, **kwargs)

    host.service.apply_patch = slow
    page = shown(host, folder, the_patch(tmp_path))
    host.run_patch(page.game_data, host.repo.available_patches[APP_ID], backup="light")
    page.back()
    assert host._game_page is None
    assert "Sample VN" in footer(host)
    go_on.set()
    ended(host)
    assert exe(folder) == PATCHED and footer(host) == "Patched Sample VN."


def test_closing_waits_for_the_patch(host, tmp_path):
    folder, go_on = make_game(tmp_path), threading.Event()
    host.service.apply_patch = lambda *_a, **_k: go_on.wait(20) and {"success": True, "logs": []}
    host.run_patch(steam(folder), {"steam_app_id": APP_ID})
    host.plan_close()
    assert not host._destroyed
    go_on.set()
    wait_until(lambda: host._destroyed)


# ---- which game a patch is for


def ask_which(host, tmp_path, saved=True):
    folder = make_game(tmp_path)
    page = shown(host, folder)
    host.repo.choose_patch_game = MagicMock(return_value=saved)
    question = {"patch": "/p/a.zip", "name": "a.zip", "answer": None,
                "candidates": [{"app_id": APP_ID, "name": "Sample VN"}, {"app_id": "900002", "name": "Sample VN Blue"}]}
    patch_question.ask(host, question)
    assert page.confirming
    return page


@pytest.mark.parametrize("saved, line, color", [
    (True, "Your choice is saved.", COLOR_SUCCESS),
    (False, "Your choice counts until Furokuya closes, but it could not be saved. "
            "See ~/.local/share/furokuya/furokuya.log for the reason.", COLOR_WARNING)])
def test_the_answer_is_stored_and_the_page_is_read_again(host, tmp_path, saved, line, color):
    page = ask_which(host, tmp_path, saved)
    press(host, ACTION_RIGHT, ACTION_SELECT)
    wait_until(lambda: not host._scan_running and not jobs.running(host))
    host.repo.choose_patch_game.assert_called_once_with("/p/a.zip", "900002")
    assert footer(host) == line and host.lbl_status.cget("text_color") == color
    assert not page.confirming


def test_an_answer_that_cannot_be_used_is_said(host, tmp_path):
    ask_which(host, tmp_path)
    host.repo.choose_patch_game.side_effect = RuntimeError("The patch is gone.")
    press(host, ACTION_SELECT)
    wait_until(lambda: not host._scan_running and not jobs.running(host))
    assert footer(host) == "The patch is gone."


def test_the_patch_answer_waits_for_a_scan(host, tmp_path):
    ask_which(host, tmp_path)
    host._scan_running = True
    press(host, ACTION_SELECT)
    host.repo.choose_patch_game.assert_not_called()
    assert "still scanning" in footer(host)
    host._scan_running = False


# ---- playing


def test_play_starts_the_game_once(host, tmp_path, monkeypatch):
    go_on, asked = threading.Event(), []

    def play(app_id, game):
        asked.append((app_id, game["name"]))
        assert go_on.wait(20)

    monkeypatch.setattr(steam_play, "play", play)
    page = shown(host, make_game(tmp_path))
    host.run_play(APP_ID, page.game_data)
    wait_until(lambda: asked)
    assert footer(host) == "Starting Sample VN…"
    host.run_play(APP_ID, page.game_data)
    assert footer(host) == LAUNCHING_MESSAGE
    go_on.set()
    wait_until(lambda: not host._game_starting)
    assert footer(host) == "Steam is starting Sample VN." and no_dialog(host)
    assert asked == [(APP_ID, "Sample VN")]


def test_a_game_that_did_not_start_says_why(host, tmp_path, monkeypatch):
    monkeypatch.setattr(steam_play, "play", MagicMock(side_effect=SteamStartError(steam_play.NO_STEAM)))
    host.run_play(APP_ID, steam(make_game(tmp_path)))
    told = dialog(host)
    assert told.title == "Sample VN was not started" and told.body == footer(host) == steam_play.NO_STEAM
    assert not host._game_starting


@pytest.fixture
def launches(monkeypatch):
    calls = MagicMock()
    monkeypatch.setattr(luna, "launch_disabled_reason", lambda *_a: "")
    monkeypatch.setattr(luna, "launch_game_with_luna", calls)
    monkeypatch.setattr(luna, "wait_for_skip_reason", lambda _launched: "")
    return calls


def test_luna_starts_the_game_once(host, tmp_path, launches):
    go_on, game = threading.Event(), steam(make_game(tmp_path))
    launches.side_effect = lambda *_a: go_on.wait(20)
    host.run_luna_launch(APP_ID, game)
    assert footer(host) == "Starting Sample VN with LunaTranslator…"
    host.run_luna_launch(APP_ID, game)
    assert footer(host) == LAUNCHING_MESSAGE
    go_on.set()
    wait_until(lambda: not host._game_starting)
    assert launches.call_count == 1 and footer(host) == "Launching Sample VN with LunaTranslator…"


@pytest.mark.parametrize("error, line", [
    (RuntimeError("No Proton prefix"), "No Proton prefix"), (RuntimeError(), "LunaTranslator could not be started.")])
def test_a_luna_launch_that_failed_can_be_tried_again(host, tmp_path, launches, error, line):
    game = steam(make_game(tmp_path))
    launches.side_effect = error
    host.run_luna_launch(APP_ID, game)
    told = dialog(host)
    assert told.title == "LunaTranslator" and told.body == line
    told.press("OK")
    launches.side_effect = None
    host.run_luna_launch(APP_ID, game)
    wait_until(lambda: "Launching Sample VN" in footer(host))


def test_luna_that_was_left_out_afterwards_is_said(host, tmp_path, launches, monkeypatch):
    monkeypatch.setattr(luna, "wait_for_skip_reason", lambda _launched: "the game was closed")
    host.run_luna_launch(APP_ID, steam(make_game(tmp_path)))
    assert dialog(host).body == "LunaTranslator was not started for Sample VN: the game was closed"
    assert footer(host) == dialog(host).body


def test_luna_that_was_left_out_does_not_replace_what_a_job_says(host, tmp_path, launches, monkeypatch):
    go_on = threading.Event()
    monkeypatch.setattr(luna, "wait_for_skip_reason", lambda _launched: go_on.wait(20) and "the game was closed")
    host.run_luna_launch(APP_ID, steam(make_game(tmp_path)))
    wait_until(lambda: not host._game_starting)
    host._game_starting = True
    host.lbl_status.configure(text="Starting another game…")
    go_on.set()
    assert dialog(host).title == "LunaTranslator" and footer(host) == "Starting another game…"


# ---- the settings the answers are saved in


def test_settings_that_cannot_be_saved_are_said_and_kept(host, monkeypatch):
    monkeypatch.setattr(host.config_manager, "update_and_save", lambda *_a, **_k: False)
    assert host._save_settings({STEAM_KEY: "none"}) is False
    assert dialog(host).title == "Settings" and footer(host).startswith("Settings could not be saved.")
    host.dialogs.top().press("OK")
    monkeypatch.setattr(host.config_manager, "update_and_save", lambda *_a, **_k: True)
    assert host._save_settings({STEAM_KEY: "none"}) is True and footer(host) == "Settings saved."


def test_a_game_steam_has_not_finished_is_asked_about(host, tmp_path, monkeypatch):
    monkeypatch.setattr(steam_guard, "is_steam_running", lambda **_kw: True)
    folder = make_steam_game(tmp_path)
    assert apply(tmp_path, folder, make_patch(tmp_path / "one", {"game.exe": b"PATCH-1"}))
    write_app_manifest(folder, flags="2")
    host.run_rollback({**game_record(folder), "is_installed": True})
    asked = dialog(host)
    assert asked.title == "Steam has not finished this game" and "Steam has not finished" in asked.body
    asked.press("Try anyway")
    ended(host)
    assert exe(folder) == b"ORIGINAL-EXE"


def test_a_game_that_is_not_from_steam_is_not_restored_by_it(host, tmp_path, monkeypatch):
    monkeypatch.setattr(PatchExecutionEngine, "_spawn_steam_validate", lambda *_a, **_kw: pytest.fail("Steam was started"))
    folder = make_game(tmp_path / "Own")
    the_patch = make_patch(tmp_path, {"game.exe": b"PATCH"})
    assert apply(tmp_path, folder, the_patch)
    install_folder.remember_confirmed(host.config_manager, folder)
    host.run_steam_restore({**game_record(folder), "is_non_steam": True, "is_installed": True}, the_patch, APP_ID)
    asked = dialog(host)
    ended(host)
    assert "Steam cannot restore its files" in asked.body and "nothing was changed" in footer(host)
    assert exe(folder) == b"PATCH"


SAMPLE = {"name": "sample.zip", "question": "q1", "candidates": [{"app_id": "900001", "name": "Sample A"}], "answer": None}
MORE = [{"app_id": f"90000{number}", "name": "Sample A" if number < 3 else "Sample B"} for number in (1, 2, 3)]


@pytest.mark.parametrize("more, line, why", [
    ({}, "sample.zip may be for this game.", "part number"),
    ({"name": "sample.part2.rar"}, "sample.part2.rar may be for this game.", "split archive"),
    ({"one_of": 3}, "sample.zip is one of 3 patches for this game and its add-ons.", "Choose which"),
    ({"candidates": MORE[:2]}, "sample.zip fits this game and one more.", "remembers"),
    ({"candidates": MORE}, "sample.zip fits this game and 2 more.", "remembers"),
])
def test_the_question_says_why_furokuya_does_not_know(more, line, why):
    said = patch_question.ask_lines({**SAMPLE, **more})
    assert said[0] == line and why in said[1]


@pytest.mark.parametrize("answer, said", [
    (None, "You can change this later on the game's page."), ("900003", "Now it is for Sample B."),
    ("900002", "Now it is for Sample A (App 900002)."), ("", "Now Furokuya does not use it for this game."),
])
def test_the_question_says_what_was_chosen_before(answer, said):
    assert patch_question._so_far({**SAMPLE, "candidates": MORE, "answer": answer}) == said


def test_which_game_is_not_asked_during_a_job(host, tmp_path):
    page = shown(host, make_game(tmp_path), the_patch(tmp_path))
    jobs.begin(host)
    patch_question.ask(host, SAMPLE)
    assert not page.confirming


def test_a_restore_that_fails_still_says_that_a_copy_was_kept(host, tmp_path):
    folder = make_game(tmp_path)
    host.run_patch(steam(folder), the_patch(tmp_path), backup="full")
    ended(host)
    (backup,) = (folder / ".backup").iterdir()
    backup.rename(tmp_path / "gone")
    old = folder.with_name(f".{folder.name}.furokuya-old")  # of an earlier crash, with other files
    old.mkdir()
    (old / "game.exe").write_bytes(b"ANOTHER")
    host._rescan_pending = False
    host.run_rollback(steam(folder))
    ended(host)
    wait_until(lambda: len(host._open_overlays) == 2)
    told = " ".join(shown.body for shown in host._open_overlays)
    assert "No valid backup found" in told and ".furokuya-old-kept-" in told


def test_a_refusal_carries_the_note(host, tmp_path):
    refused = {"success": False, "error": "Close it.", "error_code": GAME_RUNNING_ERROR_CODE, "notes": ["Kept a copy."]}
    host.service.restore_backup = MagicMock(return_value=refused)
    host.run_rollback(steam(make_game(tmp_path)))
    told = dialog(host)
    assert "Close it." in told.body and "Kept a copy." in told.body


def test_the_reason_of_a_failure_is_not_a_note(host):
    result = {"success": False, "logs": ["Steam said no.", "A copy is left."], "notes": ["A copy is left."]}
    assert host._mutation_detail(result, "Failed") == "Steam said no."


def test_the_confirmed_action_uses_the_data_of_now(host, tmp_path, monkeypatch):
    folder = make_game(tmp_path)
    patch_data = the_patch(tmp_path)
    apply(tmp_path, folder, patch_data)
    page = shown(host, folder, patch_data)
    monkeypatch.setattr(host, "run_patch", MagicMock())
    page._reapply()
    assert page.confirming
    moved = {**host._all_supported_games[APP_ID], "path": str(tmp_path / "elsewhere")}
    host.library.show_scan_result({APP_ID: moved})
    press(host, ACTION_RIGHT, ACTION_SELECT)
    assert host.run_patch.call_args.args[0]["path"] == str(tmp_path / "elsewhere")


def test_a_steam_restore_that_fails_still_says_what_was_moved(host, tmp_path):
    folder = make_game(tmp_path)
    host.run_patch(steam(folder), the_patch(tmp_path), backup="full")
    ended(host)
    (folder / "mod.txt").write_bytes(b"my mod")
    host._rescan_pending = False
    with patch.object(PatchExecutionEngine, "_spawn_steam_validate", return_value=False):
        host.run_steam_restore(steam(folder), app_id=APP_ID)
        ended(host)
        wait_until(lambda: len(host._open_overlays) == 2)
    told = " ".join(shown.body for shown in host._open_overlays)
    assert "Steam could not be started" in told and "mod.txt" in told and ".furokuya-moved-aside/" in told
