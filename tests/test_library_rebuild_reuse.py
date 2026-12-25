"""Library rebuilds keep the cards they still need, the image cache is kept per
size, card geometry is worked out once per layout step, and the saved first view
in SMB mode says "Checking" until the share answers."""

import threading
import time
from unittest.mock import MagicMock, patch

import pytest
from PIL import Image

from vnpatchmanager import VNPatchManagerApp
from vnpatchmanager.cover_art_manager import CoverArtManager
from vnpatchmanager.gui.status import status_word


@pytest.fixture
def app(temp_config_dir):
    with patch.object(VNPatchManagerApp, "refresh_data"):
        instance = VNPatchManagerApp()
    instance.withdraw()
    yield instance
    try:
        instance.destroy()
    except Exception:
        pass


def _games(tmp_path, names=("Alpha VN", "Beta VN", "Gamma VN")):
    games = {}
    for idx, name in enumerate(names, start=1):
        path = tmp_path / f"game{idx}"
        path.mkdir(exist_ok=True)
        games[f"90000{idx}"] = {"name": name, "path": str(path), "is_installed": True}
    return games


def _pump(app, predicate, timeout=5.0):
    end = time.time() + timeout
    while time.time() < end:
        app.update()
        if predicate():
            return True
        time.sleep(0.01)
    return False


def _card_ids(app):
    return {str(e["app_id"]): e["card"] for e in app._card_entries}


def _settle(app):
    assert _pump(app, lambda: app._active_render_job is None)


# --- card reuse -------------------------------------------------------------------


def test_filter_keeps_surviving_cards_and_destroys_the_rest(app, tmp_path):
    app._populate_game_list(_games(tmp_path))
    _settle(app)
    before = _card_ids(app)
    assert len(before) == 3

    app.search_var.set("alpha")
    app._apply_filters_and_render()
    _settle(app)
    after = _card_ids(app)
    assert set(after) == {"900001"}
    assert after["900001"] is before["900001"]
    assert not before["900002"].winfo_exists()
    assert len(app.scrollable_games.winfo_children()) == 1


def test_widening_the_filter_reuses_old_cards_and_builds_only_new_ones(app, tmp_path):
    app._populate_game_list(_games(tmp_path))
    _settle(app)
    app.search_var.set("alpha")
    app._apply_filters_and_render()
    _settle(app)
    kept = _card_ids(app)["900001"]

    created = []
    from vnpatchmanager.gui import games_tab

    real = games_tab.create_poster_card

    def counting(*args, **kwargs):
        created.append(args[1])
        return real(*args, **kwargs)

    with patch.object(games_tab, "create_poster_card", counting):
        app.search_var.set("")
        app._apply_filters_and_render()
        _settle(app)
    assert sorted(created) == ["900002", "900003"]
    assert _card_ids(app)["900001"] is kept


def test_sort_change_regrids_the_same_cards(app, tmp_path):
    app._populate_game_list(_games(tmp_path))
    _settle(app)
    before = _card_ids(app)
    app.sort_var.set("Z-A")
    app._apply_filters_and_render()
    _settle(app)
    after = _card_ids(app)
    assert all(after[k] is before[k] for k in before)
    assert [e["app_id"] for e in app._card_entries] == ["900003", "900002", "900001"]
    assert app._poster_col_count >= 3
    columns = [int(after[k].grid_info()["column"]) for k in ("900003", "900002", "900001")]
    assert columns == [0, 1, 2]


def test_a_card_is_rebuilt_when_what_it_shows_changes(app, tmp_path):
    games = _games(tmp_path)
    app._populate_game_list(games)
    _settle(app)
    before = _card_ids(app)
    games["900002"]["status_info"] = dict(
        games["900002"]["status_info"], has_local_patch=True, status_word="Ready", status_color=None
    )
    games["900002"]["status_info"].pop("status_color")
    app._apply_filters_and_render()
    _settle(app)
    after = _card_ids(app)
    assert after["900001"] is before["900001"]
    assert after["900002"] is not before["900002"]
    assert not before["900002"].winfo_exists()


def test_new_scan_result_builds_new_cards_and_banners_follow_them(app, tmp_path):
    app._populate_game_list(_games(tmp_path))
    _settle(app)
    old = _card_ids(app)
    app._populate_game_list(_games(tmp_path))  # new dicts for the same games
    _settle(app)
    new = _card_ids(app)
    assert set(new) == set(old) == set(_games(tmp_path))
    assert all(not card.winfo_exists() for card in old.values())
    assert all(new[k] is not old[k] for k in new)
    for widgets in app._banner_widgets.values():
        assert all(label.winfo_exists() for label, _name, _size in widgets)
    assert set(app._banner_widgets) == set(new)


def test_switching_view_rebuilds_cards_for_the_other_layout(app, tmp_path):
    app._populate_game_list(_games(tmp_path))
    _settle(app)
    before = _card_ids(app)
    app.view_var.set("List")
    app._apply_filters_and_render()
    _settle(app)
    after = _card_ids(app)
    assert len(after) == 3 and set(after) == set(before)
    assert all(after[k] is not before[k] for k in after)
    assert len(app.scrollable_games.winfo_children()) == 3


# --- card geometry per step ---------------------------------------------------------


def test_geometry_is_cached_per_layout_step(app):
    first = app._poster_geometry(1000)
    assert app._poster_geometry(1005) is first
    assert app._poster_geometry(1000 + 210)["col_count"] == first["col_count"] + 1
    assert set(app._geometry_cache) == {1000 // 210, 1210 // 210}


def test_column_weights_are_set_once_per_step(app, tmp_path):
    app.scrollable_games.winfo_width = lambda: 1000
    calls = []
    real = app.scrollable_games.grid_columnconfigure
    app.scrollable_games.grid_columnconfigure = lambda *a, **k: (calls.append(a), real(*a, **k))[1]
    app._populate_game_list(_games(tmp_path))
    _settle(app)
    first_pass = len(calls)
    assert first_pass == app._poster_col_count
    app._apply_filters_and_render()
    _settle(app)
    assert len(calls) == first_pass  # same step: no grid_columnconfigure again

    app.scrollable_games.winfo_width = lambda: 1000 + 3 * 210
    app._apply_filters_and_render()
    _settle(app)
    assert len(calls) > first_pass


# --- image cache per size -----------------------------------------------------------


def test_each_image_size_has_its_own_cache_limit(tmp_path):
    mgr = CoverArtManager(cache_dir=tmp_path)
    mgr.MAX_CACHE_SIZE = 2
    for n in range(1, 4):
        Image.new("RGB", (200, 300), (n, n, n)).save(tmp_path / f"90000{n}.jpg")
    poster, thumb = (180, 270), (48, 72)
    for n in range(1, 4):
        mgr.get_cover_image(f"90000{n}", size=poster)
    # Only two posters fit; the third evicted the oldest.
    assert ("900001", poster) not in mgr._image_cache
    assert ("900003", poster) in mgr._image_cache
    # Thumbnails fill their own list and leave the posters alone.
    for n in range(1, 4):
        mgr.get_cover_image(f"90000{n}", size=thumb)
    assert mgr._image_cache.size_count(poster) == 2
    assert mgr._image_cache.size_count(thumb) == 2
    assert ("900002", poster) in mgr._image_cache
    assert ("900003", poster) in mgr._image_cache


def test_image_cache_drops_the_least_recently_used_entry(tmp_path):
    mgr = CoverArtManager(cache_dir=tmp_path)
    mgr.MAX_CACHE_SIZE = 2
    for n in range(1, 4):
        Image.new("RGB", (200, 300), (n, n, n)).save(tmp_path / f"90000{n}.jpg")
    size = (180, 270)
    mgr.get_cover_image("900001", size=size)
    mgr.get_cover_image("900002", size=size)
    mgr.get_cover_image("900001", size=size)  # touch: 900002 is now the oldest
    mgr.get_cover_image("900003", size=size)
    assert ("900001", size) in mgr._image_cache
    assert ("900002", size) not in mgr._image_cache


def test_invalidate_clears_every_size_of_one_game(tmp_path):
    mgr = CoverArtManager(cache_dir=tmp_path)
    Image.new("RGB", (200, 300)).save(tmp_path / "900001.jpg")
    mgr.get_cover_image("900001", size=(180, 270))
    mgr.get_cover_image("900001", size=(48, 72))
    mgr.invalidate_memory_cache("900001")
    assert len(mgr._image_cache) == 0


# --- SMB saved first view says "Checking" ------------------------------------------


def _prepare(app, tmp_path, mode):
    game = {"name": "Sample VN", "path": str(tmp_path / "game"), "is_installed": True}
    (tmp_path / "game").mkdir(exist_ok=True)
    app.config_manager.config["mode"] = mode
    app.steam_scanner.get_installed_games = MagicMock(return_value={"900001": dict(game)})
    app.steam_scanner.get_owned_games = MagicMock(return_value={})
    app.vndb_scanner.cache["900001"] = {
        "is_vn": True,
        "has_18plus_en_patch": True,
        "vn_title": "Sample VN",
        "cached_at": time.time(),
    }
    app.vndb_scanner.sync_vndb_snapshot = MagicMock(return_value=False)
    app.vndb_scanner.check_app_ids = MagicMock(return_value={})
    app.cover_manager.download_cover = MagicMock(return_value=False)
    app.cover_manager.download_hero = MagicMock()
    app._folder_missing = lambda: False


def _card_texts(app):
    out = []

    def walk(widget):
        try:
            out.append(str(widget.cget("text")))
        except Exception:
            pass
        for child in widget.winfo_children():
            walk(child)

    for entry in app._card_entries:
        walk(entry["card"])
    return out


def test_smb_saved_view_shows_checking_then_the_real_status(app, tmp_path):
    _prepare(app, tmp_path, "smb")
    gate = threading.Event()
    app.repo.refresh_patches = lambda *a, **k: gate.wait(5)

    app.refresh_data()
    assert _pump(app, lambda: "900001" in app._all_supported_games)
    assert _pump(app, lambda: "Checking" in _card_texts(app))
    assert app._all_supported_games["900001"]["status_info"]["status_word"] == "Checking"
    assert "No patch" not in _card_texts(app)

    gate.set()
    assert _pump(app, lambda: not app._scan_running)
    _settle(app)
    word = app._all_supported_games["900001"]["status_info"]["status_word"]
    assert word == "Missing"
    texts = _card_texts(app)
    assert "Checking" not in texts and "Missing" in texts


def test_smb_connect_failure_falls_back_to_the_normal_offline_view(app, tmp_path):
    _prepare(app, tmp_path, "smb")

    def refresh(*a, **k):
        app.repo.smb_offline = True

    app.repo.refresh_patches = refresh
    app.refresh_data()
    assert _pump(app, lambda: not app._scan_running and "900001" in app._all_supported_games)
    _settle(app)
    assert app._all_supported_games["900001"]["status_info"]["status_word"] != "Checking"
    assert "Checking" not in _card_texts(app)
    assert _pump(app, lambda: "offline" in app.lbl_status.cget("text").lower())


def test_a_failed_scan_does_not_leave_the_checking_badge(app, tmp_path):
    _prepare(app, tmp_path, "smb")

    def boom(*a, **k):
        raise RuntimeError("share exploded")

    app.repo.refresh_patches = boom
    app.refresh_data()
    assert _pump(app, lambda: not app._scan_running)
    _settle(app)
    assert "900001" in app._all_supported_games
    assert app._all_supported_games["900001"]["status_info"]["status_word"] != "Checking"
    assert "Checking" not in _card_texts(app)


def test_local_mode_saved_view_is_not_marked_checking(app, tmp_path):
    _prepare(app, tmp_path, "local")
    gate = threading.Event()
    app.repo.refresh_patches = lambda *a, **k: gate.wait(5)
    app.refresh_data()
    assert _pump(app, lambda: "900001" in app._all_supported_games)
    assert app._all_supported_games["900001"]["status_info"].get("checking") is not True
    gate.set()
    assert _pump(app, lambda: not app._scan_running)


def test_checking_is_a_neutral_status_word():
    assert status_word({"checking": True, "has_local_patch": True}) == "Checking"
    assert status_word({"has_local_patch": True}) == "Ready"
