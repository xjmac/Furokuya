"""Scans, covers and jobs beside each other: what is shown first, what waits for what, and what is skipped offline."""

import errno
import os
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from furokuya.backup_manager import BackupManager
from furokuya.config_manager import ConfigManager
from furokuya.cover_art_manager import DOWNLOAD_POOL_SIZE
from furokuya.patch_execution import PatchExecutionEngine
from furokuya.qt import artwork_jobs, covers, jobs
from furokuya.qt.action_state import RESCAN_BUSY_MESSAGE, game_action_blocked
from furokuya.qt.scan_note import scan_note
from furokuya.scan_status import ScanStatus
from furokuya.vndb_scanner import VNDBScanner
from tests.qt.helpers import wait_until
from tests.qt.test_library import _record
from tests.qt.test_library_use import CLEAN, MISSING, PATCHED, READY, chips, filled, games, select

SEARCH_NOVELS = VNDBScanner.search_novels  # conftest.py puts another in its place
ALL = [READY, PATCHED, "900003", CLEAN]


@pytest.fixture
def shelf(empty, monkeypatch, tmp_path):
    return filled(empty, monkeypatch, tmp_path, games(tmp_path))


@pytest.fixture
def host(shelf):
    wait_until(lambda: not outside_work(shelf.host))
    return shelf.host


def outside_work(host) -> bool:
    return host._scan_running or host._rescan_pending or jobs.running(host)


def idle(host) -> None:
    wait_until(lambda: not outside_work(host) and host._gui_queue.empty())


def held(host, monkeypatch) -> threading.Event:
    """A scan that waits at the folder with the patches."""
    go_on, begun = threading.Event(), threading.Event()

    def refresh(**_kw):
        begun.set()
        assert go_on.wait(20)

    monkeypatch.setattr(host.repo, "refresh_patches", refresh)
    host.refresh_data()
    wait_until(begun.is_set)
    return go_on


# -- what a scan says


def test_the_scan_is_shown_before_vndb_answers(host, monkeypatch):
    answer, asked = threading.Event(), threading.Event()

    def ask(timeout_sec=8, force=False):
        asked.set()
        assert answer.wait(20)
        host.vndb_scanner.cache[READY]["rating"] = 8.5
        return True

    monkeypatch.setattr(host.vndb_scanner, "sync_vndb_snapshot", ask)
    host._rescan_pending = True  # game actions wait for the scan
    host.refresh_data()
    wait_until(lambda: asked.is_set() and not host._rescan_pending)
    assert host._scan_running and host.library.shown.ids() == ALL
    host.lbl_status.configure(text="Something the user did")
    answer.set()
    idle(host)
    assert host._all_supported_games[READY]["status_info"]["rating"] == 8.5
    assert host.status.message == "Something the user did"


def test_nothing_is_drawn_again_when_vndb_has_no_news(host, monkeypatch):
    shown = []
    monkeypatch.setattr(host.library, "show_vndb_news", lambda *_args: shown.append(1))
    host.refresh_data()
    idle(host)
    assert shown == []


def test_an_error_during_a_scan_is_said_and_the_next_scan_works(host, monkeypatch):
    with monkeypatch.context() as broken:
        broken.setattr(host.steam_scanner, "get_installed_games", lambda: 1 / 0)
        host.refresh_data()
        idle(host)
    assert host.status.message == "Error: division by zero" and host.library.shown.ids() == ALL
    host.refresh_data()
    idle(host)
    assert "division" not in host.status.message


@pytest.mark.parametrize("manual", [False, True])
def test_only_a_press_on_scan_asks_a_vndb_that_was_away(host, monkeypatch, manual):
    forgot, how = [], []
    monkeypatch.setattr(host.vndb_scanner, "clear_offline", lambda: forgot.append(1))
    monkeypatch.setattr(host.repo, "refresh_patches", lambda **options: how.append(options))
    host.manual_scan() if manual else host.refresh_data()
    idle(host)
    assert (forgot, how) == (([1], [{"manual": True}]) if manual else ([], [{}]))


def test_presses_during_a_scan_lead_to_one_more(host, monkeypatch):
    go_on = held(host, monkeypatch)
    more = []
    monkeypatch.setattr(host.repo, "refresh_patches", lambda **options: more.append(options))
    host.refresh_data()
    host.manual_scan()
    host.refresh_data()
    go_on.set()
    idle(host)
    assert more == [{"manual": True}] and not host._scan_requested and not host._scan_requested_manual


def test_old_records_are_asked_about_and_shortcuts_are_not(host, monkeypatch):
    asked = []
    owned = host.steam_scanner.get_owned_games()
    monkeypatch.setattr(host.steam_scanner, "get_owned_games", lambda: {
        **owned, "3000000000": {"name": "Sample shortcut", "is_non_steam": True}})
    monkeypatch.setattr(host.vndb_scanner, "outdated_ids", lambda ids: [one for one in ids if one != READY])
    monkeypatch.setattr(host.vndb_scanner, "check_app_ids", asked.append)
    host.refresh_data()
    idle(host)
    assert [sorted(ids) for ids in asked] == [[PATCHED, "900003", CLEAN]]


# -- a share


@pytest.mark.parametrize("fails", [False, True])
def test_a_share_that_is_not_there_leaves_no_checking(empty, monkeypatch, tmp_path, fails):
    def refresh(**_kw):
        if fails:
            raise RuntimeError("share exploded")
        empty.host.repo.smb_offline = True

    window = filled(empty, monkeypatch, tmp_path, games(tmp_path))
    window.host.config_manager.config["mode"] = "smb"
    window.host._all_supported_games = {}
    monkeypatch.setattr(window.host.repo, "refresh_patches", refresh)
    window.host.refresh_data()
    idle(window.host)
    words = {app_id: game["status_info"]["status_word"] for app_id, game in window.host._all_supported_games.items()}
    assert words == {READY: "Ready", PATCHED: "Patched", "900003": "Missing", CLEAN: "Clean"}
    assert chips(window)[:2] == ["All 4", "Ready 1"]
    assert ("share exploded" if fails else "Offline") in window.host.status.message


def test_patches_on_this_computer_are_never_being_checked(host, monkeypatch):
    host._all_supported_games = {}
    go_on = held(host, monkeypatch)
    wait_until(lambda: host._all_supported_games)
    assert {game["status_info"]["status_word"] for game in host._all_supported_games.values()} == {
        "Ready", "Patched", "Missing", "Clean"}
    go_on.set()
    idle(host)


# -- which games


def test_only_visual_novels_are_listed(host, monkeypatch, tmp_path):
    found = {
        "0": {"name": "Steam App #0", "path": "", "is_installed": False},
        "900010": {"name": "Ordinary Game", "path": "", "is_installed": False},
        "900020": {"name": "Sample Novel Without Patch", "path": "", "is_installed": False},
        "900021": {"name": "Steam App #900021", "path": "", "is_installed": False},
        "900077": {"name": "Steam App #900077", "path": "", "is_installed": False},
        "900088": {"name": "Furokuya", "path": str(tmp_path), "is_installed": True, "is_non_steam": True},
        "900099": {"name": "My Shortcut", "path": str(tmp_path), "is_installed": True, "is_non_steam": True},
        "900100": {"name": "Sample Catalog Novel", "path": str(tmp_path), "is_installed": True, "is_non_steam": True},
    }
    monkeypatch.setattr(host.steam_scanner, "get_owned_games", lambda: {key: dict(game) for key, game in found.items()})
    monkeypatch.setattr(host.repo, "available_patches", {"900010": {"steam_app_id": "900010", "game_name": "Ordinary Game", "actions": []}})
    host.vndb_scanner.cache = {}
    host.vndb_scanner.bundled_db = {
        "900077": _record("900077", "Sample Catalog Novel", plus=True),
        "900010": {"is_vn": False},
        "900020": _record("900020", "Sample Novel Without Patch"),
        "900021": {**_record("900021", "Sample Novel Without Patch", vn_id="v900020"), "is_addon": True},  # its DLC
    }
    monkeypatch.setattr(host.vndb_scanner, "novel_named", type(host.vndb_scanner).novel_named.__get__(host.vndb_scanner))
    host.refresh_data()
    idle(host)
    assert set(host._all_supported_games) == {"900020", "900077", "900100"}


@pytest.mark.parametrize("state, listed", [("patched", True), ("backup", True), ("untouched", False)])
def test_a_game_that_furokuya_changed_stays_in_the_library(host, tmp_path, state, listed):
    """VNDB may take a novel away, or its patch. What was done to the files can still be undone."""
    folder = tmp_path / "changed"
    folder.mkdir()
    (folder / "game.exe").write_bytes(b"GAME")
    if state == "patched":
        (folder / ".patch_applied.json").write_text("{}")
    if state == "backup":
        BackupManager.create_backup(folder, "900050", "Sample VN")
    host.vndb_scanner.bundled_db, host.vndb_scanner.cache = {}, {"900050": {"is_vn": False}}
    found = host.library.build_supported({
        "900050": {"name": "Sample VN", "path": str(folder), "is_installed": True},
        "900051": {"name": "Not installed", "path": ""},
    })
    assert list(found) == (["900050"] if listed else [])
    if listed:
        status = found["900050"]["status_info"]
        assert (status["is_patched"], status["has_backup"]) == (state == "patched", state == "backup")


def test_an_added_game_on_a_network_folder_that_does_not_answer_stays_listed(host, tmp_path, monkeypatch):
    folder = tmp_path / "nas"
    folder.mkdir()
    exe = folder / "game.exe"
    exe.write_bytes(b"MZ")
    ConfigManager().note_added_shortcut(3000000007, "Sample Far VN")
    host.config_manager.note_added_shortcut(3000000007, "Sample Far VN")
    real = os.stat

    def stat(path, *args, **kwargs):
        if isinstance(path, (str, os.PathLike)) and str(path).startswith(str(folder)):
            raise OSError(errno.EHOSTDOWN, "Host is down", str(path))
        return real(path, *args, **kwargs)

    monkeypatch.setattr(os, "stat", stat)
    (game,) = host.library.build_supported({"3000000007": {
        "name": "Sample Far VN", "path": str(folder), "exe_path": str(exe), "is_installed": False, "is_non_steam": True,
        "shortcut_app_id": 3000000007,
    }}).values()
    assert (game["name"], game["is_installed"]) == ("Sample Far VN", False)


def test_the_scan_reads_the_mark_that_no_patch_is_needed(host, tmp_path):
    folder = tmp_path / "marked"
    folder.mkdir()
    shortcut = {"name": "Sample VN", "path": str(folder), "is_non_steam": True, "shortcut_app_id": "3000000008",
                "exe_path": str(folder / "a.exe"), "is_installed": True}
    host.config_manager.note_added_shortcut(3000000008, "Sample VN")
    host.config_manager.note_no_patch_needed(3000000008, True)
    (game,) = host.library.build_supported({"3000000008": dict(shortcut)}).values()
    assert game["status_info"]["status_word"] == "Patched" and game["status_info"]["no_patch_needed"]
    host.config_manager.note_no_patch_needed(3000000008, False)
    (game,) = host.library.build_supported({"3000000008": dict(shortcut)}).values()
    assert game["status_info"]["status_word"] != "Patched" and not game["status_info"].get("no_patch_needed")


# -- after a job


def test_after_a_job_only_its_game_is_read_again(host, monkeypatch, tmp_path):
    games_shown = host._all_supported_games
    other = games_shown[PATCHED]["status_info"]
    walks = []
    monkeypatch.setattr(host.repo, "refresh_patches", lambda **_kw: walks.append(1))
    (tmp_path / CLEAN / ".patch_applied.json").write_text("{}")
    host._mutation_succeeded("Patched Sample D clean.", app_id=CLEAN)
    idle(host)
    assert games_shown[CLEAN]["status_info"]["is_patched"] and games_shown[PATCHED]["status_info"] is other
    assert walks == [] and host.status.message == "Patched Sample D clean."


def test_a_scan_from_before_a_change_does_not_open_the_games_again(host, monkeypatch):
    go_on = held(host, monkeypatch)
    jobs.expect_rescan(host, None)
    go_on.set()
    wait_until(lambda: not host._scan_running)
    assert game_action_blocked(host) and host.status.message == RESCAN_BUSY_MESSAGE
    host.refresh_data()
    idle(host)
    assert not game_action_blocked(host)


def test_a_scan_that_ends_during_a_job_leaves_its_line_and_the_bar_alone(shelf, host, monkeypatch):
    go_on = held(host, monkeypatch)
    jobs.announce(host, "Copying files 3/9")
    job = jobs.begin(host)
    go_on.set()
    wait_until(lambda: not host._scan_running and host._gui_queue.empty())
    assert host.status.message == "Copying files 3/9" and host.progress.busy
    host.shell.setSearchText("sample")
    wait_until(lambda: not host.library._search_timer.isActive())
    assert host.status.message == "Copying files 3/9"
    jobs.finished(host, job)
    host._stop_progress()
    assert not host.progress.busy


def test_a_job_that_ends_during_a_scan_leaves_the_bar_running(host, monkeypatch):
    go_on = held(host, monkeypatch)
    host._start_mutation(lambda: None)
    wait_until(lambda: not jobs.busy(host))
    host._stop_progress()
    assert host.progress.busy
    go_on.set()
    idle(host)
    assert not host.progress.busy


# -- covers


def app_with(download_cover, download_hero=lambda *_a, **_kw: False, offline=lambda: False):
    manager = SimpleNamespace(
        download_cover=download_cover, download_hero=download_hero, begin_scan=lambda: None,
        get_cached_path=lambda app_id: Path("/home/deck/none") / app_id,
    )
    return SimpleNamespace(cover_manager=manager, vndb_scanner=SimpleNamespace(is_offline=offline), run_on_main_thread=lambda _act: None)


def many(count: int) -> dict:
    return {str(900001 + number): {"name": f"Sample VN {number}"} for number in range(count)}


def test_covers_are_fetched_a_few_at_a_time():
    lock, together, now, most = threading.Lock(), threading.Barrier(DOWNLOAD_POOL_SIZE, timeout=20), [0], [0]

    def download(app_id, game_data=None):
        with lock:
            now[0] += 1
            most[0] = max(most[0], now[0])
        together.wait()
        with lock:
            now[0] -= 1
        return False

    covers.prefetch(app_with(download), many(3 * DOWNLOAD_POOL_SIZE), threading.Event(), lambda _app_id: None)
    assert most[0] == DOWNLOAD_POOL_SIZE == artwork_jobs.DOWNLOAD_POOL_SIZE == 3


def test_one_error_stops_nothing_and_offline_skips_the_rest():
    asked, away = [], [False]

    def download(app_id, game_data=None):
        asked.append(app_id)
        if app_id == "900003":
            away[0] = True
        raise RuntimeError("network down")

    covers.prefetch(app_with(download, offline=lambda: away[0]), many(40), threading.Event(), lambda _app_id: None)
    assert {"900001", "900002", "900003"} <= set(asked) and len(asked) < 40


def test_a_stopped_round_fetches_nothing_more():
    asked, wide, cancel = [], [], threading.Event()

    def download(app_id, game_data=None):
        asked.append(app_id)
        cancel.set()

    covers.prefetch(app_with(download, lambda *_a, **_kw: wide.append(1)), many(40), cancel, lambda _app_id: None)
    assert 1 <= len(asked) <= DOWNLOAD_POOL_SIZE and wide == []


def test_slow_covers_hold_up_neither_scans_nor_games(host, monkeypatch):
    fetching, release = threading.Event(), threading.Event()

    def slow(app_id, game_data=None):
        fetching.set()
        assert release.wait(20)
        return False

    monkeypatch.setattr(host.cover_manager, "download_cover", slow)
    try:
        host.refresh_data()
        wait_until(lambda: fetching.is_set() and not host._scan_running)
        assert not game_action_blocked(host) and not host.progress.busy
        first = host._cover_cancel
        host.manual_scan()
        assert host._scan_running and first.is_set()  # begins at once, and ends the first round
        wait_until(lambda: not host._scan_running)
    finally:
        release.set()
    idle(host)


def test_while_vndb_is_away_no_cover_is_asked_for(host, monkeypatch):
    asked, over, fetch = [], [], covers.prefetch
    monkeypatch.setattr(host.cover_manager, "download_cover", lambda app_id, game_data=None: asked.append(app_id))
    monkeypatch.setattr(host.vndb_scanner, "is_offline", lambda: True)
    monkeypatch.setattr(covers, "prefetch", lambda *args: (fetch(*args), over.append(1)))
    host.refresh_data()
    idle(host)
    wait_until(lambda: over)
    assert asked == [] and host.status.message.startswith("Offline")


def test_added_games_get_their_covers_from_the_same_place(empty):
    """With the settings of the user, such as the one for adult pictures."""
    host = empty.host
    assert host.non_steam_manager.cover_manager is host.cover_manager


def test_new_art_replaces_the_picture_of_the_selected_game(shelf, host, tmp_path):
    from PIL import Image

    select(shelf, CLEAN)
    wait_until(lambda: not host.stage.fading and host.stage._showing is not None and host.stage._showing[0] == CLEAN)
    before = host.stage._current[0]
    path = host.cover_manager.get_cached_hero_path(CLEAN)
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (600, 200), (200, 40, 40)).save(path)
    host.follow_stage(CLEAN)
    wait_until(lambda: not host.stage.fading and host.stage._current[0] is not before)
    shown = host.stage._current[0]
    color = shown.pixelColor(shown.width() // 2, 20)
    assert color.red() > 1.4 * max(color.green(), color.blue())


def test_art_that_comes_during_the_fade_to_its_game_is_shown(shelf, host, monkeypatch):
    select(shelf, CLEAN)
    stage = host.stage
    wait_until(lambda: not stage.fading and stage._showing is not None and stage._showing[0] == CLEAN)
    # The other game is not really selected, so a late look at the library would rightly go back to the one that is.
    stage.ready.disconnect()
    monkeypatch.setattr(stage, "_request", lambda: None)
    old, ground, _url = stage._current
    key = (READY, *stage._showing[1:])
    first, second = old.copy(), old.copy()
    stage._begin(first, ground, key)
    assert stage.fading
    stage._begin(first, ground, key)  # the same again changes nothing
    assert stage._after is None
    stage._begin(second, ground, key)
    wait_until(lambda: not stage.fading)
    assert stage._current[0] is second


def test_what_is_said_about_the_patch_folder():
    repo = SimpleNamespace(scan_status=ScanStatus("complete"), available_patches={"900001": {}}, questions=[])
    assert scan_note(repo) == ""
    repo.scan_status = ScanStatus("failed", "no_access", "Furokuya may not read the patch folder /home/deck/Patches.")
    assert scan_note(repo) == (
        "Furokuya may not read the patch folder /home/deck/Patches. The patches found before are still shown.")
    repo.available_patches = {}
    assert scan_note(repo) == "Furokuya may not read the patch folder /home/deck/Patches."
    repo.scan_status = ScanStatus("partial", "limit", "One.", warnings=("One.", "Two."))
    assert scan_note(repo) == "One. (1 more in the log.)"
    repo.scan_status = ScanStatus("complete")
    repo.questions = [{"patch": "p", "name": "p", "candidates": [], "answer": None}]
    assert scan_note(repo) == "1 patch fits more than one game. Open the game to choose."


def test_a_game_that_steam_numbered_anew_keeps_its_pictures(host, monkeypatch):
    adopted = []
    monkeypatch.setattr(host.cover_manager, "adopt_art", lambda *ids: adopted.append(ids))
    owned = host.steam_scanner.get_owned_games()
    monkeypatch.setattr(host.steam_scanner, "get_installed_games", lambda: {CLEAN: {**owned[CLEAN], "old_app_id": "900077"}})
    host.library.refresh_data()
    idle(host)
    assert adopted == [(CLEAN, "900077")]


def test_one_game_that_cannot_be_read_does_not_hide_the_others(host, monkeypatch):
    compute = host.library.compute_status

    def one_breaks(app_id, game):
        if str(app_id) == PATCHED:
            raise ValueError("no number")
        return compute(app_id, game)

    monkeypatch.setattr(host.library, "compute_status", one_breaks)
    host.library.refresh_data()
    idle(host)
    assert set(host._all_supported_games) == {READY, MISSING, CLEAN}


@pytest.mark.parametrize("name", ["give_missing_icons", "settle_hiding"])
def test_what_steam_does_not_take_is_no_failed_scan(host, monkeypatch, name):
    def refuse():
        raise OSError("the file is locked")

    called = []
    monkeypatch.setattr(host.non_steam_manager, "give_missing_icons", lambda: called.append("give_missing_icons"))
    monkeypatch.setattr(host.non_steam_manager, "settle_hiding", lambda: called.append("settle_hiding"))
    monkeypatch.setattr(host.non_steam_manager, name, refuse)
    host.library.refresh_data()
    idle(host)
    assert len(called) == 1 and "ailed" not in host.status.message and len(host._all_supported_games) == 4


def test_a_game_of_the_user_gets_its_novel_by_its_name(host, tmp_path, monkeypatch):
    monkeypatch.setattr(host.non_steam_manager, "match_vn_metadata", lambda _name, *_a: {"vndb_id": None})
    monkeypatch.setattr(host.vndb_scanner, "novel_named", lambda _name: {"vn_id": "v900009", "vn_title": "Sample no Uta"})
    game = {"name": "My sample", "path": str(tmp_path), "exe_path": str(tmp_path / "game.exe"), "is_non_steam": True, "made_by_furokuya": True}
    (found,) = host.library.build_supported({"2988863485": game}).values()
    assert found["vndb"]["vn_id"] == "v900009" and found["name"] == "My sample"


def test_one_bad_game_does_not_hide_the_others(host, monkeypatch):
    real = PatchExecutionEngine.get_patch_status
    bad = host._all_supported_games[READY]["path"]

    def status(path, *args):
        if str(path) == str(bad):
            raise RuntimeError("cannot be read")
        return real(path, *args)

    monkeypatch.setattr(PatchExecutionEngine, "get_patch_status", staticmethod(status))
    host.refresh_data()
    idle(host)
    assert set(host._all_supported_games) == set(ALL) - {READY}


def test_only_an_added_game_the_list_does_not_have_is_looked_up(host, tmp_path, monkeypatch):
    scanner, manager = host.vndb_scanner, host.config_manager
    for name in ("ask_for_names", "novel_named"):
        monkeypatch.setattr(scanner, name, getattr(type(scanner), name).__get__(scanner))
    asked = []
    row = {"id": "v900200", "title": "Mihon no Minato", "aliases": ["Lantern & Harbor"], "olang": "ja"}
    monkeypatch.setattr(scanner, "search_novels", SEARCH_NOVELS.__get__(scanner))
    monkeypatch.setattr(scanner, "_post_query", lambda payload, **_kw: asked.append(payload["filters"][2]) or {"results": [row]})
    manager.note_added_shortcut(5, "Lantern And Harbor")

    def own(app_id, name):
        return {"name": name, "path": str(tmp_path), "is_non_steam": True, "shortcut_app_id": app_id}

    found = {"5": own("5", "Lantern And Harbor"), "6": own("6", "Some Web Browser"),
             "900099": {"name": "Some Steam Game", "path": str(tmp_path)}}
    assert host.library.names_to_ask(found) == ["Lantern And Harbor"]
    for _again in range(2):
        scanner.ask_for_names(host.library.names_to_ask(found))
    assert asked == ["lantern and harbor"]
    added = host.library.build_supported(found)["5"]
    assert added["name"] == "Lantern And Harbor" and added["vndb"]["vn_id"] == "v900200"
    assert host.library.tab_logic.origin_of(added) == "japanese"

    manager.note_added_shortcut(7, "Another Harbor")
    assert host.library.names_to_ask({"7": own("7", "Another Harbor")}) == ["Another Harbor"]
    manager.note_chosen_novel(7, {"vn_id": "v7", "vn_title": "Another"})  # the user's own choice
    assert host.library.names_to_ask({"7": own("7", "Another Harbor")}) == []


def test_a_game_of_the_user_with_its_english_title_is_japanese(host, tmp_path, monkeypatch):
    host.vndb_scanner.cache["900100"] = {**_record("900100", "Mihon no Akari", lang="ja"), "steam_title": "Sample Lantern"}
    monkeypatch.setattr(host.service, "_include_in_library", lambda *_args: True)
    found = host.library.build_supported({"-5": {"name": "Sample Lantern", "path": str(tmp_path), "is_non_steam": True}})["-5"]
    assert host.library.tab_logic.origin_of(found) == "japanese" and found["name"] == "Sample Lantern"
