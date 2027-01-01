"""The library's data: what a scan shows, and how the list changes."""

import json
import threading
import time
from pathlib import Path

from PySide6.QtCore import QObject, QSize
from PIL import Image

from furokuya.gui.furoko import _look_of
from furokuya.qt.action_state import SCAN_QUEUED_MESSAGE
from furokuya.qt.constants import APPLY, GET_PATCH, PLAY, SHOW_AGAIN
from furokuya.qt.furoko import _saying_so, look_name
from furokuya.qt.library import Shown
from furokuya.qt.outside import APPLIED_MESSAGE
from furokuya.scan_status import FAILED, ScanStatus
from furokuya.steam_scanner import SteamScanner

from tests.qt.helpers import find, seek, wait_until


SLICE_LIMIT = 60  # ms. Here it takes half as long


def _row(app_id: str, **extra) -> dict:
    row = {
        "appId": app_id,
        "title": app_id,
        "statusWord": "Clean",
        "coverUrl": f"{app_id}/0",
        "selected": False,
        "installed": True,
        "step": "Open",
    }
    row.update(extra)
    return row


def test_the_list_moves_rows_and_never_resets():
    parent = QObject()
    model = Shown(parent)
    cases = (
        (["A", "B", "C"], ["A", "D", "B"]),
        (["A", "C"], ["B", "A"]),
        (["A", "B"], ["B", "A"]),
        (["A", "B", "C"], ["C", "A", "B"]),
        (["A", "B", "C"], ["B", "C", "A"]),
        (["A", "B"], ["D", "A", "B"]),
        (["B", "A"], ["D", "A", "B"]),
        (["A", "B"], ["B", "D", "A"]),
        (["X", "A"], ["A", "D"]),
    )
    for start, end in cases:
        model.sync([_row(app_id) for app_id in start])
        model.sync([_row(app_id) for app_id in end])
        assert model.ids() == end
    assert model.resets == 0
    model.sync([_row(app_id) for app_id in ("A", "B", "C")])
    changed = []
    structural = []
    model.dataChanged.connect(lambda top, bottom, _roles: changed.append((top.row(), bottom.row())))
    model.rowsInserted.connect(lambda *_args: structural.append("insert"))
    model.rowsRemoved.connect(lambda *_args: structural.append("remove"))
    model.rowsMoved.connect(lambda *_args: structural.append("move"))
    model.sync([_row(app_id, statusWord="Ready") for app_id in ("A", "B", "C")])
    assert changed == [(0, 2)]
    assert structural == []
    assert model.resets == 0
    model.beginResetModel()
    model.endResetModel()
    assert model.resets == 1


def test_a_game_keeps_the_same_stand_in():
    assert look_name("900001") == _look_of("900001").name
    assert look_name("900001") == look_name("900001")
    assert look_name("900002") == _look_of("900002").name


def _save(host):
    def update(changes, remove=(), *, user_confirmed=False):
        host.config_manager.config.update(changes)
        for key in remove:
            host.config_manager.config.pop(key, None)
        return True

    return update


def _record(app_id: str, title: str, **extra) -> dict:
    return {
        "is_vn": True,
        "vn_id": extra.get("vn_id", f"v{app_id}"),
        "vn_title": title,
        "original_language": extra.get("lang", "en"),
        "steam_title": title,
        "has_18plus_en_patch": extra.get("plus", False),
        "other_titles": list(extra.get("other_titles", ())),
        "aliases": list(extra.get("aliases", ())),
        "rating": extra.get("rating"),
    }


def _owned(specs) -> dict:
    owned = {}
    for spec in specs:
        game = {"name": spec["title"], "is_installed": bool(spec.get("path"))}
        if spec.get("path"):
            game["path"] = spec["path"]
        owned[spec["id"]] = game
    return owned


def arm(window, monkeypatch, tmp_path, specs):
    """Point a scan at invented games. Nothing here talks to Steam or the network."""
    host = window.host
    host.config_manager.config["mode"] = "local"
    host.config_manager.config["local_path"] = str(tmp_path)
    monkeypatch.setattr(host.config_manager, "update_and_save", _save(host))
    owned = _owned(specs)
    monkeypatch.setattr(host.steam_scanner, "get_installed_games", lambda: {})
    monkeypatch.setattr(host.steam_scanner, "get_owned_games", lambda: {key: dict(value) for key, value in owned.items()})
    monkeypatch.setattr(SteamScanner, "get_addons", lambda games: {})
    monkeypatch.setattr(host.repo, "refresh_patches", lambda join_running=False, manual=False: None)
    for name in ("clear_offline", "check_app_ids", "ask_for_names"):
        monkeypatch.setattr(host.vndb_scanner, name, lambda *args, **kwargs: None)
    monkeypatch.setattr(host.vndb_scanner, "is_offline", lambda: False)
    monkeypatch.setattr(host.vndb_scanner, "sync_vndb_snapshot", lambda timeout_sec=8, force=False: False)
    monkeypatch.setattr(host.vndb_scanner, "outdated_ids", lambda ids: [])
    monkeypatch.setattr(host.vndb_scanner, "novel_named", lambda name: None)
    monkeypatch.setattr(host.vndb_scanner, "load_details", lambda vn_id: None)
    monkeypatch.setattr(host.non_steam_manager, "give_missing_icons", lambda: None)
    monkeypatch.setattr(host.non_steam_manager, "settle_hiding", lambda: None)
    monkeypatch.setattr(host.cover_manager, "download_cover", lambda app_id, game_data=None: False)
    monkeypatch.setattr(host.cover_manager, "download_hero", lambda app_id, game_data=None: False)
    monkeypatch.setattr(host.cover_manager, "adopt_art", lambda *args, **kwargs: None)
    monkeypatch.setattr("furokuya.steam_guard.pending_file", lambda share_dir=None: tmp_path / "pending.json")
    for spec in specs:
        extra = {key: value for key, value in spec.items() if key not in ("id", "title")}
        host.vndb_scanner.cache[spec["id"]] = _record(spec["id"], spec["title"], **extra)
        if spec.get("patch"):
            host.repo.available_patches[spec["id"]] = {"game_name": spec["title"]}

    def scan():
        host.library.main_slices.clear()
        host.library.refresh_data()
        wait_until(lambda: not host._scan_running)

    return owned, scan


def _backup(folder: Path) -> None:
    kept = folder / ".backup" / "backup_1"
    kept.mkdir(parents=True)
    (kept / "manifest.json").write_text(json.dumps({
        "timestamp": 1,
        "files": {"readme.txt": {"sha256": "abc"}},
        "is_clean_original": True,
    }))


def test_filters_search_sort_and_the_button(empty, monkeypatch, tmp_path):
    ready = tmp_path / "ready"
    backed = tmp_path / "backed"
    played = tmp_path / "played"
    ready.mkdir()
    backed.mkdir()
    played.mkdir()
    _backup(backed)
    specs = [
        {"id": "900001", "title": "Sample Alpha", "patch": True, "path": str(ready), "rating": 6.0},
        {"id": "900002", "title": "Sample Beta", "plus": True, "aliases": ["Paper Bird"]},
        {"id": "900003", "title": "Sample Gamma", "path": str(backed), "rating": 9.0},
        {"id": "900004", "title": "Sample Delta", "path": str(played), "rating": 9.0},
        {"id": "900005", "title": "Sample Epsilon", "lang": "ja", "rating": 4.0},
    ]
    _owned_games, scan = arm(empty, monkeypatch, tmp_path, specs)
    scan()
    library = empty.host.library
    assert library.shown.resets == 0
    assert library.shown.ids() == ["900001", "900002", "900004", "900005", "900003"]
    assert empty.host.shell._counts["all"] == 5
    assert empty.host.shell._counts["ready"] == 1
    assert empty.host.shell._counts["missing"] == 1
    assert empty.host.shell._counts["backup"] == 1
    assert find(empty, "card900001").property("title") == "Sample Alpha"
    assert find(empty, "card900001").property("statusWord") == "Ready"
    assert find(empty, "card900003").property("statusWord") == "Backup"
    assert empty.host.shell._hint_rows[1] == ("X", APPLY)

    empty.host.shell.selectFilter("ready")
    wait_until(lambda: library.shown.ids() == ["900001"])
    assert empty.host.status.message == "Showing 1 of 5 games."
    empty.host.shell.selectFilter("backup")
    wait_until(lambda: library.shown.ids() == ["900003"])
    empty.host.shell.selectFilter("all")
    wait_until(lambda: library.shown.rowCount() == 5)

    empty.host.shell.setSearchText("paper bird")
    assert library._search_timer.isActive()
    assert library.shown.rowCount() == 5
    wait_until(lambda: library.shown.ids() == ["900002"])
    empty.host.shell.endSearch()
    wait_until(lambda: library.shown.rowCount() == 5)

    empty.host.shell.selectSort("Rating")
    wait_until(lambda: library.shown.ids()[:2] == ["900003", "900004"])
    assert empty.host.config_manager.config["library_sort"] == "Rating"
    empty.host.shell.selectSort("A-Z")
    wait_until(lambda: library.shown.ids()[0] == "900001")

    empty.host._input._load()
    empty.host._input.screen.focus_on("900001")
    empty.host._input.publish(scroll=False, mark=False)
    empty.host.handleAction("QUICK_ACTION")
    assert empty.host.pages.gameOpen is True
    assert empty.host.pages.gameTitle == "Sample Alpha"
    # The page asks before a patch that was started in the library.
    asked = empty.host.dialogs.top()
    assert asked.title == "Apply patch"
    assert empty.host.status.message == ""
    started = []
    monkeypatch.setattr(empty.host, "run_patch", lambda game, _patch: started.append(game["name"]))
    asked.press("Apply")
    assert started == ["Sample Alpha"]
    empty.host.pages.closeGame()

    empty.host._input._load()
    empty.host._input.screen.focus_on("900002")
    empty.host._input.publish(scroll=False, mark=False)
    assert library.hinted_step() == GET_PATCH
    opened_links = []
    monkeypatch.setattr("furokuya.qt.links.webbrowser.open", lambda url: opened_links.append(url) or True)
    empty.host.handleAction("QUICK_ACTION")
    assert empty.host.pages.gameOpen is False
    assert opened_links == ["https://vndb.org/v900002"]

    empty.host._input.screen.focus_on("900004")
    empty.host._input.publish(scroll=False, mark=False)
    assert library.hinted_step() == PLAY
    monkeypatch.setattr(empty.host, "run_play", lambda app_id, _game: started.append(app_id))
    empty.host.handleAction("QUICK_ACTION")
    assert started[-1] == "900004"

    empty.host.shell.switchView()
    wait_until(lambda: library.columns == 1 and library.cellHeight >= 44)
    assert empty.host.shell.viewName == "List"
    assert "view" not in empty.host.config_manager.config


def test_one_cover_hidden_games_and_separate_libraries(empty, monkeypatch, tmp_path):
    specs = [
        {"id": "900011", "title": "Sample VN Part 1", "vn_id": "v9001", "lang": "ja", "patch": True, "path": str(tmp_path)},
        {"id": "900012", "title": "Sample VN Part 2", "vn_id": "v9001", "lang": "ja"},
        {"id": "900013", "title": "Sample VN Part 3", "vn_id": "v9001", "lang": "ja", "plus": True},
        {"id": "900014", "title": "Sample Western", "lang": "en"},
        {"id": "900015", "title": "Sample Other", "lang": "zh"},
    ]
    _owned_games, scan = arm(empty, monkeypatch, tmp_path, specs)
    scan()
    library = empty.host.library
    assert library.shown.ids() == ["900015", "900011", "900014"]
    assert find(empty, "card900011").property("title") == "Sample VN"
    assert empty.host.shell._counts["all"] == 3

    library.hide_game("900011")
    assert "Sample VN is hidden" in empty.host.status.message
    assert "900011" not in library.shown.ids()
    assert empty.host.shell.hiddenShown is True
    empty.host.shell.selectFilter("hidden")
    wait_until(lambda: library.shown.ids() == ["900011"])
    empty.host._input._load()
    empty.host._input.screen.focus_on("900011")
    assert library.hinted_step() == SHOW_AGAIN
    library.show_game("900011")
    assert "is back in the library" in empty.host.status.message
    empty.host.shell.selectFilter("all")
    wait_until(lambda: library.shown.rowCount() == 3)

    def refuse(app_id, title):
        hidden = dict(empty.host.config_manager.hidden_games())
        if title is None:
            hidden.pop(str(app_id), None)
        else:
            hidden[str(app_id)] = title
        empty.host.config_manager.config["hidden_games"] = hidden
        return False

    monkeypatch.setattr(empty.host.config_manager, "note_hidden_game", refuse)
    library.hide_game("900014")
    assert "could not be saved" in empty.host.status.message
    assert "900014" not in library.shown.ids()

    empty.host.config_manager.config["hidden_games"] = {}
    empty.host.config_manager.config["libraries"] = "separate"
    library.apply()
    assert empty.host.shell.tabsShown is True
    wait_until(lambda: seek(empty, "tabJapanese") is not None)
    assert find(empty, "tabJapanese").property("text").startswith("Japanese ")
    assert find(empty, "tabWestern") is not None
    assert find(empty, "tabOther") is not None
    japanese = [row["label"] for row in library.tabs._rows if row["which"] == "japanese"][0]
    assert japanese.endswith(" 1")
    library.open_library("western")
    wait_until(lambda: library.shown.ids() == ["900014"])
    assert empty.host.pages._library_y == 0
    empty.host.shell.setSearchText("sample other")
    wait_until(lambda: library.shown.rowCount() == 0)
    assert empty.host.status.message == "Filter active: 0 matches."
    found = library.tab_logic.elsewhere(
        library.without_hidden(empty.host._all_supported_games),
        lambda app_id, game: library.search_finds("sample other", app_id, game),
    )
    assert found == "The search finds 1 in Other."


def test_a_scan_shows_the_saved_library_then_the_result(empty, monkeypatch, tmp_path):
    specs = [{"id": "900021", "title": "Sample Saved", "rating": 7.0}]
    _owned_games, scan = arm(empty, monkeypatch, tmp_path, specs)
    seen = []
    library = empty.host.library
    saved = library.show_saved_library
    result = library.show_scan_result
    news = library.show_vndb_news

    def show_saved(games):
        seen.append("saved")
        saved(games)

    def show_result(games, generation=None):
        seen.append("result")
        result(games, generation)

    def show_news(games, generation=None):
        seen.append("vndb")
        news(games, generation)

    monkeypatch.setattr(library, "show_saved_library", show_saved)
    monkeypatch.setattr(library, "show_scan_result", show_result)
    monkeypatch.setattr(library, "show_vndb_news", show_news)
    monkeypatch.setattr(empty.host.vndb_scanner, "sync_vndb_snapshot", lambda timeout_sec=8, force=False: True)
    scan()
    # VNDB news draws the list again and keeps the footer, so the result runs once more.
    assert seen == ["saved", "result", "vndb", "result"]
    assert library.shown.ids() == ["900021"]

    empty.host.repo.scan_status = ScanStatus(state=FAILED, message="The patch folder /home/deck/patches was not found.")
    empty.host.repo.available_patches["900021"] = {"game_name": "Sample Saved"}
    library.show_scan_note()
    assert empty.host.status.message == (
        "The patch folder /home/deck/patches was not found. The patches found before are still shown."
    )

    empty.host.repo.scan_status = ScanStatus()
    empty.host.repo.questions = []
    monkeypatch.setattr(empty.host.vndb_scanner, "is_offline", lambda: True)
    library.show_scan_result({"900021": empty.host._all_supported_games["900021"]})
    assert empty.host.status.message == "Offline: showing saved data (patch share or VNDB not reachable)."


def test_an_old_generation_still_fills_the_list(empty, monkeypatch, tmp_path):
    specs = [{"id": "900031", "title": "Sample First"}, {"id": "900032", "title": "Sample Second"}]
    owned, scan = arm(empty, monkeypatch, tmp_path, specs)
    scan()
    empty.host._rescan_pending = True
    empty.host._rescan_floor = empty.host._scan_generation + 10
    owned["900033"] = {"name": "Sample Third", "is_installed": False}
    empty.host.vndb_scanner.cache["900033"] = _record("900033", "Sample Third")
    scan()
    assert empty.host.library.shown.ids() == ["900031", "900032", "900033"]
    assert empty.host._rescan_pending is True


def test_a_second_scan_runs_when_the_first_ends(empty, monkeypatch, tmp_path):
    specs = [{"id": "900041", "title": "Sample Queued"}]
    owned, _scan = arm(empty, monkeypatch, tmp_path, specs)
    gate = threading.Event()
    calls = {"n": 0}

    def owned_games():
        calls["n"] += 1
        if calls["n"] == 1:
            gate.wait(10)
        return {key: dict(value) for key, value in owned.items()}

    monkeypatch.setattr(empty.host.steam_scanner, "get_owned_games", owned_games)
    empty.host.library.refresh_data()
    wait_until(lambda: empty.host._scan_running)
    empty.host.manual_scan()
    assert empty.host.status.message == SCAN_QUEUED_MESSAGE
    assert empty.host._scan_requested is True
    gate.set()
    wait_until(lambda: calls["n"] >= 2 and not empty.host._scan_running and not empty.host._scan_requested)
    assert empty.host.library.shown.ids() == ["900041"]


def test_sixty_games_stay_quick_and_selected(empty, monkeypatch, tmp_path):
    # the window's own work counts, not what other programs take from it
    monkeypatch.setattr(time, "perf_counter", time.thread_time)
    _saying_so.cache_clear()  # the scan draws her pictures, also the first time
    specs = [{"id": str(900100 + index), "title": f"Sample Tale {index:02d}", "rating": index / 10} for index in range(60)]
    owned, scan = arm(empty, monkeypatch, tmp_path, specs)
    scan()
    library = empty.host.library
    assert library.shown.rowCount() == 60
    assert library.shown.resets == 0
    slow = max(library.main_slices, key=lambda item: item[1])
    assert slow[1] <= SLICE_LIMIT, library.main_slices
    flick = find(empty, "libraryContent")
    flick.setProperty("contentY", 80)
    wait_until(lambda: flick.property("contentY") == 80)
    empty.host._input.screen.focus_on(library.shown.ids()[4])
    empty.host._input.publish(scroll=False, mark=True)
    chosen = empty.host.input.focusName
    for index in (1, 4, 9):
        owned[str(900100 + index)]["name"] = f"Sample Tale {index:02d} Revised"
    changed = []
    library.shown.dataChanged.connect(lambda top, bottom, _roles: changed.append(top.row()))
    scan()
    assert library.shown.resets == 0
    assert empty.host.input.focusName == chosen
    assert flick.property("contentY") == 80
    assert len(set(changed)) == 3
    slow = max(library.main_slices, key=lambda item: item[1])
    assert slow[1] <= SLICE_LIMIT, library.main_slices


def test_a_thousand_games_fill_the_list(empty, monkeypatch, tmp_path):
    specs = [{"id": str(901000 + index), "title": f"Sample VN {index:04d}"} for index in range(1000)]
    _owned_games, scan = arm(empty, monkeypatch, tmp_path, specs)
    scan()
    assert empty.host.library.shown.rowCount() == 1000
    assert empty.host.library.shown.resets == 0
    assert empty.host.status.message == ""


def test_covers_arrive_off_the_window_thread(empty, monkeypatch, tmp_path):
    art = tmp_path / "art"
    art.mkdir()
    specs = [{"id": "900051", "title": "Sample Cover"}, {"id": "900052", "title": "Sample Plain"}]
    _owned_games, scan = arm(empty, monkeypatch, tmp_path, specs)
    empty.host.cover_manager.cache_dir = art
    threads = []
    main = threading.current_thread()

    def download(app_id, game_data=None):
        threads.append(threading.current_thread())
        if app_id == "900051":
            Image.new("RGB", (8, 8), (20, 40, 60)).save(art / f"{app_id}.jpg", quality=85)
            return True
        return False

    monkeypatch.setattr(empty.host.cover_manager, "download_cover", download)
    scan()
    wait_until(lambda: empty.host.library.shown._rows[0]["coverUrl"].partition("?")[2].startswith(_mtime_text(art / "900051.jpg")))
    assert threads
    assert all(thread is not main for thread in threads)
    urls = [row["coverUrl"] for row in empty.host.library.shown._rows]
    assert urls[0].startswith("file:///") and urls[1].startswith("image://covers/")
    image = empty.host.library.covers.requestImage(urls[1].split("covers/")[1], QSize(), QSize(20, 30))
    assert (image.width(), image.height()) == (20, 30)
    empty.host._stop_cover_prefetch()
    assert empty.host._cover_cancel.is_set()


def _mtime_text(path: Path) -> str:
    return str(path.stat().st_mtime_ns)


def test_another_furokuya_changes_a_game(empty, monkeypatch, tmp_path):
    folder = tmp_path / "installed"
    folder.mkdir()
    specs = [{"id": "900061", "title": "Sample Watched", "path": str(folder)}]
    _owned_games, scan = arm(empty, monkeypatch, tmp_path, specs)
    scan()
    from furokuya.qt import outside

    empty.host._status_stamps["900061"] = outside.game_stamp(folder)
    empty.host._outside_checked = 0
    (folder / ".patch_applied.json").write_text("{}")
    outside.check(empty.host)
    wait_until(lambda: "was changed in the background" in empty.host.status.message)
    assert empty.host.status.message == "Sample Watched was changed in the background."
    # The refresh that began after the change has finished, so actions are open again.
    assert empty.host._rescan_pending is False
    assert empty.host._all_supported_games["900061"]["status_info"]["status_word"] == "Patched"


def test_the_saved_view_in_smb_says_checking(empty, monkeypatch, tmp_path):
    specs = [{"id": "900071", "title": "Sample Share", "patch": True}]
    _owned_games, _scan = arm(empty, monkeypatch, tmp_path, specs)
    empty.host.config_manager.config["mode"] = "smb"
    release = threading.Event()

    def refresh_patches(join_running=False, manual=False):
        release.wait(10)

    monkeypatch.setattr(empty.host.repo, "refresh_patches", refresh_patches)
    empty.host.library.refresh_data()
    wait_until(lambda: empty.host.status.message == "Checking the patch share and VNDB")
    info = empty.host._all_supported_games["900071"]["status_info"]
    assert info["status_word"] == "Checking"
    assert empty.host.shell._counts["ready"] is None
    assert empty.host.shell._counts["all"] == 1
    release.set()
    wait_until(lambda: not empty.host._scan_running)
    assert empty.host._all_supported_games["900071"]["status_info"]["status_word"] == "Ready"


def test_the_applied_sentence_is_the_old_one():
    assert APPLIED_MESSAGE == "Steam changes that waited were applied in the background."
