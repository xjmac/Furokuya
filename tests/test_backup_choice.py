"""Which backup a patch saves is a choice: what is asked, what is remembered, and a patch without one."""

import pytest

from tests._games import (
    APP_ID, apply, cut_off_between_the_renames, game_record, leftovers, make_game, make_patch, make_steam_game,
    snapshot, steam_restore, without_backup, write_app_manifest,
)
from tests._window import body, footer, only_dialog, open_window, pump, setting
from tests._window import make_game as listed_game
from furokuya import backup_choice, install_folder, patch_execution
from furokuya.backup_choice import ASK, NON_STEAM_KEY, STEAM_KEY
from furokuya.backup_manager import BackupManager
from furokuya.config_manager import ConfigManager
from furokuya.controller_manager import ACTION_BACK, ACTION_DOWN, ACTION_RIGHT, ACTION_SELECT, ACTION_UP
from furokuya.gui import dialogs, jobs
from furokuya.gui.patch_run import PatchRun
from furokuya.ipc_service import BACKUP_CHOICE_ERROR_CODE, FurokuyaService, IPCServer
from furokuya.patch_execution import PatchExecutionEngine
from furokuya.types import BACKUP_FULL, BACKUP_KINDS, BACKUP_LIGHT, BACKUP_NONE, PATCH_BACK_UP, PATCH_PUT_IN_PLACE, Progress

PATCH = {"game.exe": b"PATCHED", "extra.xp3": b"NEW"}


@pytest.fixture(autouse=True)
def cache(tmp_path, monkeypatch):
    monkeypatch.setattr(patch_execution, "PATCH_SOURCE_ROOT", tmp_path / "cache" / "patch-sources")


def run_engine(game, patch_data, backup, logs=None):
    settings = type("Settings", (), {"config": {"mode": "local"}})()
    return PatchExecutionEngine.apply_patch(
        game_record(game), patch_data, settings, (logs if logs is not None else []).append, backup=backup
    )


# ------------------------------------------------------------ a patch without a backup


def test_a_patch_without_a_backup_takes_no_room_and_can_be_undone_through_steam(tmp_path):
    game = make_steam_game(tmp_path)
    logs = []
    assert run_engine(game, make_patch(tmp_path, PATCH), BACKUP_NONE, logs)
    assert (game / "game.exe").read_bytes() == b"PATCHED" and not (game / ".backup").exists()
    assert PATCH_BACK_UP not in [line.step for line in logs if isinstance(line, Progress)]
    assert leftovers(game.parent) == []
    assert steam_restore(game)
    assert not (game / "extra.xp3").exists()  # Steam brings the file that was replaced
    assert not (game / ".patch_applied.json").exists()


def test_without_a_backup_a_failed_patch_leaves_the_game_as_it_was(tmp_path):
    game = make_game(tmp_path)
    before = snapshot(game)
    patch_data = make_patch(tmp_path, PATCH)
    patch_data["actions"].append({"type": "copy_file", "source": "missing.dat", "destination": "{game_dir}"})
    with pytest.raises(Exception):
        run_engine(game, patch_data, BACKUP_NONE)
    assert snapshot(game) == before and leftovers(game.parent) == []


def test_no_room_is_asked_for_a_backup_nobody_wants(tmp_path, monkeypatch):
    asked = []
    monkeypatch.setattr(
        patch_execution.SpaceCheck, "require", lambda _self, game=0, cache=0: asked.append(game)
    )
    game = make_game(tmp_path)
    size = sum(len(entry[1]) for entry in snapshot(game).values() if entry[0] == "file")
    patch_data = make_patch(tmp_path, {"game.exe": b"P"})
    run_engine(game, patch_data, BACKUP_NONE)
    assert max(asked) < size
    asked.clear()
    run_engine(make_game(tmp_path / "other"), patch_data, BACKUP_FULL)
    assert min(asked) >= size


def test_a_backup_that_is_there_stays_in_use(tmp_path):
    game = make_game(tmp_path)
    original = snapshot(game)
    apply(tmp_path, game, make_patch(tmp_path, {"game.exe": b"FIRST"}))
    run_engine(game, make_patch(tmp_path, {"game.exe": b"SECOND"}), BACKUP_NONE)
    assert (game / "game.exe").read_bytes() == b"SECOND"
    BackupManager.restore_backup(game)
    assert without_backup(snapshot(game)) == original


def test_a_backup_of_an_older_version_is_kept_and_named(tmp_path):
    game = make_steam_game(tmp_path)
    apply(tmp_path, game, make_patch(tmp_path, {"game.exe": b"FIRST"}))
    kept = snapshot(game / ".backup")
    write_app_manifest(game, build="222")
    logs = []
    run_engine(game, make_patch(tmp_path, {"game.exe": b"SECOND"}), BACKUP_NONE, logs)
    assert snapshot(game / ".backup") == kept
    assert any("from an older version of the game, and no new one was saved" in line for line in logs)


def test_a_damaged_backup_is_set_aside_and_what_is_not_ours_stays(tmp_path):
    game = make_game(tmp_path)
    broken = game / ".backup" / "backup_20260101_000000"
    broken.mkdir(parents=True)
    (broken / "manifest.json").write_text("{")
    (game / ".backup" / "notes.txt").write_text("mine")
    run_engine(game, make_patch(tmp_path, PATCH), BACKUP_NONE)
    assert [entry.name for entry in (game / ".backup").iterdir()] == ["notes.txt"]
    assert len(list((game / ".furokuya-moved-aside").rglob("manifest.json"))) == 1


# ------------------------------------------------------------ when it is asked


@pytest.fixture
def service(furokuya_isolation):
    return FurokuyaService(config_manager=ConfigManager())


def ask(service, game, patch_data, non_steam=False, **options):
    record = {**game_record(game), "is_non_steam": non_steam}
    if non_steam:
        install_folder.remember_confirmed(service.config_manager, game)
    return service.apply_patch(APP_ID, game_data=record, patch_data=patch_data, **options)


@pytest.mark.parametrize("non_steam, recommended, undo", [
    (False, BACKUP_NONE, "undo the patch with Restore via Steam"), (True, BACKUP_LIGHT, "this patch cannot be undone"),
])
def test_it_asks_before_anything_is_done(service, tmp_path, non_steam, recommended, undo):
    game = make_game(tmp_path)
    before = snapshot(game)
    result = ask(service, game, make_patch(tmp_path, PATCH), non_steam, ignore_update=True)
    assert (result["success"], result["error_code"]) == (False, BACKUP_CHOICE_ERROR_CODE)
    assert result["backup_size"] == len(b"ORIGINAL-EXE" + b"ORIGINAL-SCRIPT") and result["free"] > 0
    assert undo in result["error"]
    assert [action["params"] for action in result["actions"]] == [
        {"app_id": APP_ID, "ignore_update": True, "backup": kind} for kind in BACKUP_KINDS
    ]
    assert [a["params"]["backup"] for a in result["actions"] if a["recommended"]] == [recommended]
    assert snapshot(game) == before


def test_a_game_a_crash_left_without_its_folder_is_put_back_before_the_question(service, tmp_path):
    game = make_game(tmp_path)
    cut_off_between_the_renames(game)
    result = ask(service, game, make_patch(tmp_path, PATCH))
    assert result["error_code"] == BACKUP_CHOICE_ERROR_CODE and result["backup_size"] > 0
    assert (game / "game.exe").read_bytes() == b"ORIGINAL-EXE"


def light(game):
    return BackupManager.is_light(BackupManager.get_latest_backup(game)[1])


def kind_of_backup(game):
    if not BackupManager.has_clean_backup(game):
        return BACKUP_NONE
    return BACKUP_LIGHT if light(game) else BACKUP_FULL


@pytest.mark.parametrize("answer", BACKUP_KINDS)
def test_the_answer_counts(service, tmp_path, answer):
    game = make_game(tmp_path)
    service.config_manager.config[STEAM_KEY] = BACKUP_FULL if answer == BACKUP_NONE else BACKUP_NONE  # the answer wins over it
    assert ask(service, game, make_patch(tmp_path, PATCH), backup=answer)["success"]
    assert kind_of_backup(game) == answer
    # A patch is in the game now, so there is nothing to ask about any more.
    service.config_manager.config[STEAM_KEY] = ASK
    assert ask(service, game, make_patch(tmp_path, PATCH))["success"]
    assert kind_of_backup(game) == answer


@pytest.mark.parametrize("non_steam, key", [(False, STEAM_KEY), (True, NON_STEAM_KEY)])
@pytest.mark.parametrize("choice, saves", [
    *((kind, kind) for kind in BACKUP_KINDS), ("always", BACKUP_FULL), ("never", BACKUP_NONE),  # the last two are old names
])
def test_each_kind_of_game_has_its_own_setting(service, tmp_path, non_steam, key, choice, saves):
    service.config_manager.config[key] = choice
    game, other = make_game(tmp_path), make_game(tmp_path / "other")
    patch_data = make_patch(tmp_path, PATCH)
    assert ask(service, game, patch_data, non_steam)["success"]
    assert kind_of_backup(game) == saves
    assert ask(service, other, patch_data, not non_steam)["error_code"] == BACKUP_CHOICE_ERROR_CODE


@pytest.mark.parametrize("value", [None, True, "", "yes", ["full"]])
def test_an_unknown_setting_means_ask(value):
    assert backup_choice.chosen({STEAM_KEY: value}, False) == ASK


def test_the_answer_reaches_the_service_over_the_socket():
    calls = []

    class Service:
        def apply_patch(self, app_id, log_callback=None, **options):
            calls.append(options)

    server = IPCServer(Service(), socket_path=None)
    for value in ("none", "light", "full", "yes", True, ["full"], None):
        server._call_service("apply_patch", {"app_id": APP_ID, "backup": value}, print)
    assert calls == [{"backup": "none"}, {"backup": "light"}, {"backup": "full"}, {}, {}, {}, {}]


# ------------------------------------------------------------ the steps on the page


def test_a_run_without_a_backup_has_three_steps():
    run = PatchRun(APP_ID, "Sample VN", saves_backup=False)
    run.hear(Progress("x", PATCH_PUT_IN_PLACE))
    assert run.step_text == "Step 3 of 3" and run.now == "Putting the game in place"
    assert not any("backup" in text for _number, text in run.steps)
    run.ended = True
    assert run.step_text == "All 3 steps are done"


# ------------------------------------------------------------ the window


@pytest.fixture
def app(temp_config_dir):
    with open_window() as window:
        yield window


def start(app, tmp_path, non_steam=False):
    game = {**listed_game(tmp_path), "is_non_steam": non_steam}
    folder = tmp_path / f"game_{APP_ID}"
    (folder / "game.exe").write_bytes(b"ORIGINAL")
    if non_steam:
        install_folder.remember_confirmed(app.config_manager, folder)
    app.run_patch(game, make_patch(tmp_path, PATCH))
    pump(app, lambda: dialogs.open_dialogs(app))
    return folder


def press(app, *actions):
    for action in actions:
        app._handle_controller_action(action)
        app.update()


def saved(key):
    return ConfigManager().config[key]


@pytest.mark.parametrize("non_steam, first", [(False, "No backup"), (True, "Light backup")])
def test_the_window_asks_and_the_default_has_the_focus(app, tmp_path, non_steam, first):
    folder = start(app, tmp_path, non_steam)
    dialog = only_dialog(app)
    assert body(dialog).startswith("Save a backup first? Light backup: only the original files the patch replaces.")
    assert dialog.button_texts()[dialog.focus_index] == first
    press(app, ACTION_SELECT)
    pump(app, lambda: (folder / "extra.xp3").exists())
    pump(app, lambda: not jobs.busy(app))
    assert kind_of_backup(folder) == (BACKUP_LIGHT if non_steam else BACKUP_NONE)
    assert (saved(STEAM_KEY), saved(NON_STEAM_KEY)) == (ASK, ASK)


@pytest.mark.parametrize("non_steam, key, choice", [(False, STEAM_KEY, BACKUP_NONE), (True, NON_STEAM_KEY, BACKUP_LIGHT)])
def test_dont_ask_again_is_remembered_for_this_kind_of_game(app, tmp_path, non_steam, key, choice):
    folder = start(app, tmp_path, non_steam)
    press(app, ACTION_UP, ACTION_SELECT, ACTION_DOWN, ACTION_SELECT)
    pump(app, lambda: (folder / "extra.xp3").exists())
    pump(app, lambda: not jobs.busy(app))
    others = {STEAM_KEY, NON_STEAM_KEY} - {key}
    assert saved(key) == choice and [saved(other) for other in others] == [ASK]


def test_cancel_changes_nothing_and_remembers_nothing(app, tmp_path):
    folder = start(app, tmp_path)
    press(app, ACTION_UP, ACTION_SELECT, ACTION_BACK)
    assert not dialogs.open_dialogs(app) and footer(app) == "Sample VN: nothing was changed."
    assert not (folder / "extra.xp3").exists() and saved(STEAM_KEY) == ASK


def test_settings_change_the_choice_for_each_kind_of_game(app):
    app._open_settings("backups")
    app.update()
    press(app, ACTION_RIGHT, ACTION_SELECT, ACTION_DOWN, ACTION_RIGHT, ACTION_SELECT)
    assert (saved(STEAM_KEY), saved(NON_STEAM_KEY)) == (BACKUP_NONE, BACKUP_LIGHT)
    assert app._settings_page.focused().name == "Other games: Light backup"
    setting(app, "Games from Steam: Ask every time").press()
    assert saved(STEAM_KEY) == ASK
