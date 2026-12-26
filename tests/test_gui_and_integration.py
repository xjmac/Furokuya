import gc
import threading
import time
import pytest
from unittest.mock import patch, MagicMock
import customtkinter as ctk
from vnpatchmanager import VNPatchManagerApp, PatchExecutionEngine, BackupManager
from vnpatchmanager.gui import dialogs, jobs, theme

from tests._window import pump


@pytest.fixture
def app_instance(temp_config_dir, mock_steam_structure, mock_patch_repo):
    """Instantiates VNPatchManagerApp with harmless initial setup."""
    orig_refresh = VNPatchManagerApp.refresh_data
    with patch.object(VNPatchManagerApp, "refresh_data"):
        app = VNPatchManagerApp()
    # Restore real refresh_data method on the app instance
    app.refresh_data = orig_refresh.__get__(app, VNPatchManagerApp)
    app.withdraw()
    yield app
    try:
        app.destroy()
    except Exception:
        pass
    # Finalise leftover Tk fonts here, not in a later test's worker thread.
    gc.collect()


def run_refresh(app, timeout=30.0):
    """Run refresh_data through its real worker thread and wait for it to finish."""
    app.refresh_data()
    end = time.time() + timeout
    while time.time() < end:
        app.update()
        if not app._scan_running:
            return
        time.sleep(0.01)
    raise AssertionError("refresh_data worker did not finish")


def test_app_init_and_layout(app_instance):
    assert app_instance.header is not None
    assert app_instance.chip_bar is not None
    assert app_instance.settings_host is not None
    # Header, filter chips, library, status line; Settings only when it is opened.
    rows = [app_instance.header, app_instance.chip_bar, app_instance.body, app_instance.status_row]
    assert [part.grid_info().get("row") for part in rows] == [0, 1, 2, 3]
    assert app_instance.library_host.grid_info() and not app_instance.detail_host.grid_info()
    assert not app_instance.settings_host.winfo_manager()
    # One set of services, shared with the service that runs the game actions.
    service = app_instance.service
    assert (app_instance.repo, app_instance.steam_scanner) == (service.repo, service.steam_scanner)
    assert app_instance.cover_manager.steamgriddb_client is app_instance.steamgriddb_client
    assert app_instance.config_manager is not None
    assert app_instance.steam_scanner is not None
    assert app_instance.repo is not None
    assert app_instance.cover_manager is not None
    assert app_instance.progress_bar is not None


def test_steam_deck_screen_aware_geometry(app_instance):
    # Tests that the application properly initializes with compact handheld/deck minimum dimensions
    assert app_instance._min_width in (760, 800)
    assert app_instance._min_height in (480, 520)
    # The window really has that limit, and starts no smaller.
    limit = app_instance.tk.call("wm", "minsize", ".")
    assert tuple(limit) == (app_instance._min_width, app_instance._min_height)
    width, height = map(int, app_instance.geometry().split("+")[0].split("x"))
    assert width >= app_instance._min_width and height >= app_instance._min_height


@pytest.mark.parametrize(
    "game_mode, screen, limit, size",
    [
        (True, (1280, 800), (800, 520), "1280x800+0+0"),
        (False, (1280, 800), (760, 480), "1000x610"),
        (False, (1920, 1080), (800, 520), "1060x680"),
    ],
)
def test_the_window_size_follows_the_screen(temp_config_dir, game_mode, screen, limit, size):
    with patch.object(VNPatchManagerApp, "refresh_data"), \
         patch("vnpatchmanager.gui.app_window.SteamOSHelper.is_game_mode", return_value=game_mode), \
         patch.object(VNPatchManagerApp, "winfo_screenwidth", return_value=screen[0]), \
         patch.object(VNPatchManagerApp, "winfo_screenheight", return_value=screen[1]), \
         patch.object(VNPatchManagerApp, "geometry", autospec=True) as geometry, \
         patch.object(VNPatchManagerApp, "minsize", autospec=True) as minsize:
        app = VNPatchManagerApp()
    try:
        assert (app._min_width, app._min_height) == limit
        minsize.assert_called_once_with(app, *limit)
        wanted = [call.args[1] for call in geometry.call_args_list if len(call.args) > 1]
        assert wanted == [size]
    finally:
        app.destroy()
        gc.collect()


def test_toggle_settings_fields(app_instance):
    from vnpatchmanager.gui import MODE_LOCAL_DISPLAY, MODE_SMB_DISPLAY
    # Test local mode: frame_local is visible, frame_smb is hidden
    def shown():
        return [bool(frame.grid_info()) for frame in (app_instance.frame_local, app_instance.frame_smb)]

    app_instance._toggle_settings_fields("local")
    assert shown() == [True, False]
    app_instance._toggle_settings_fields(MODE_SMB_DISPLAY)
    assert shown() == [False, True]
    app_instance._toggle_settings_fields(MODE_LOCAL_DISPLAY)
    assert shown() == [True, False]


def test_browse_local_path(app_instance):
    from unittest.mock import patch
    from vnpatchmanager.gui import dialogs

    # Browse opens the pad picker; its desktop "System picker…" button opens the native one.
    with patch("tkinter.filedialog.askdirectory", return_value="/selected/custom/path"):
        app_instance._browse_local_path()
        picker = dialogs.open_dialogs(app_instance)[-1]
        picker.system_pick(dialogs.PICK_FOLDER)
        assert app_instance.entry_local_path.get() == "/selected/custom/path"
    assert dialogs.open_dialogs(app_instance) == []

    # User cancels dialog -> path unchanged
    with patch("tkinter.filedialog.askdirectory", return_value=""):
        app_instance._browse_local_path()
        picker = dialogs.open_dialogs(app_instance)[-1]
        picker.system_pick(dialogs.PICK_FOLDER)
        picker.cancel()
        assert app_instance.entry_local_path.get() == "/selected/custom/path"


def test_settings_button_opens_sheet_and_stays_in_header(app_instance):
    assert app_instance.btn_settings.cget("text") == "Settings"
    with patch("vnpatchmanager.gui.app_window.SteamOSHelper.is_game_mode", return_value=True):
        app_instance._apply_header_compact()
    assert app_instance.btn_settings.cget("text") == "Settings"
    app_instance.deiconify()
    for geom in ("760x480", "1060x680"):
        app_instance.geometry(geom)
        app_instance.update()
        button = app_instance.btn_settings
        header = app_instance.header
        assert button.winfo_ismapped()
        assert button.winfo_rootx() + button.winfo_width() <= header.winfo_rootx() + header.winfo_width() + 1

    app_instance._focused_zone = "HEADER"
    app_instance._focused_header_idx = 3
    app_instance.update_controller_prompts("HEADER")
    assert "Settings" in app_instance.lbl_prompt_hints.cget("text")
    app_instance._focused_header_idx = 1
    app_instance.update_controller_prompts("HEADER")
    assert app_instance.lbl_prompt_hints.cget("text") == "A  Select     B  Back"

    app_instance.btn_settings.invoke()
    app_instance.update()
    assert app_instance._settings_open is True
    assert app_instance.entry_local_path.winfo_ismapped()
    assert app_instance.entry_sgdb_key.winfo_ismapped()
    assert app_instance.btn_save.winfo_ismapped()


def test_save_settings(app_instance, temp_config_dir):
    cfg_dir, cfg_file = temp_config_dir

    app_instance.var_mode.set("smb")
    app_instance.entry_local_path.delete(0, "end")
    app_instance.entry_local_path.insert(0, "/custom/local/path")

    app_instance.smb_entries["smb_server"].delete(0, "end")
    app_instance.smb_entries["smb_server"].insert(0, "nas.example")

    with patch.object(app_instance, "refresh_data") as mock_refresh:
        app_instance.save_settings()
        mock_refresh.assert_called_once()

    assert app_instance.config_manager.config["mode"] == "smb"
    assert app_instance.config_manager.config["local_path"] == "/custom/local/path"
    assert app_instance.config_manager.config["smb_server"] == "nas.example"
    import json
    saved = json.loads(cfg_file.read_text(encoding="utf-8"))
    assert saved["mode"] == "smb"
    assert saved["local_path"] == "/custom/local/path"
    assert saved["smb_server"] == "nas.example"
    from vnpatchmanager.version import __version__
    assert f"v{__version__}" in app_instance.lbl_version.cget("text")


def test_refresh_data_filtering(app_instance, mock_steam_structure, mock_patch_repo):
    owned_games = {
        "900001": {
            "name": "Synthetic VN Alpha",
            "path": mock_steam_structure["game1"]["path"],
            "library_path": mock_steam_structure["game1"]["library_path"],
            "is_installed": True
        },
        "900002": {
            "name": "Synthetic VN Beta",
            "path": mock_steam_structure["game2"]["path"],
            "library_path": mock_steam_structure["game2"]["library_path"],
            "is_installed": True
        },
        "905555": {
            "name": "Steam App #905555",
            "path": "",
            "library_path": "",
            "is_installed": False
        },
        "907777": {
            "name": "Synthetic Passion (No 18+ Patch Required)",
            "path": "",
            "library_path": "",
            "is_installed": False
        },
        "909999": {
            "name": "Unrelated Non-VN Game",
            "path": "",
            "library_path": "",
            "is_installed": False
        }
    }
    available_patches = {
        "900001": mock_patch_repo["patch1_manifest"],
        "900002": mock_patch_repo["patch2_manifest"],
        "900003": mock_patch_repo["patch3_manifest"] # Game not installed
    }

    app_instance.steam_scanner.get_owned_games = MagicMock(return_value=owned_games)
    app_instance.steam_scanner.get_installed_games = MagicMock(return_value=owned_games)
    app_instance.repo.refresh_patches = MagicMock()
    app_instance.repo.available_patches = available_patches
    app_instance.cover_manager.download_cover = MagicMock(return_value=True)
    # Hero art would otherwise go to the Steam CDN and the cover cache (A5-H2).
    app_instance.cover_manager.download_hero = MagicMock(return_value=False)
    mock_vndb_data = {
        "900001": {"is_vn": True, "vn_id": "v90001", "vn_title": "Synthetic VN Alpha", "has_18plus_en_patch": False},
        "900002": {"is_vn": True, "vn_id": "v90002", "vn_title": "Synthetic VN Beta", "has_18plus_en_patch": False},
        "905555": {"is_vn": True, "vn_id": "v90555", "vn_title": "Synthetic Uninstalled VN", "has_18plus_en_patch": True},
        "907777": {"is_vn": True, "vn_id": "v90777", "vn_title": "Synthetic Passion", "has_18plus_en_patch": False}
    }
    app_instance.vndb_scanner.bundled_db = mock_vndb_data
    app_instance.vndb_scanner.cache = {}
    app_instance.vndb_scanner.get_cached_vns = MagicMock(return_value=mock_vndb_data)
    app_instance.vndb_scanner.check_app_ids = MagicMock(return_value=mock_vndb_data)
    app_instance.vndb_scanner.sync_vndb_snapshot = MagicMock(return_value=True)

    app_instance.config_manager.config["local_path"] = mock_steam_structure["game1"]["path"]
    run_refresh(app_instance)

    filtered = app_instance._all_supported_games

    # 905555 is an uninstalled visual novel with an English 18+ patch.
    assert "905555" in filtered
    assert filtered["905555"]["name"] == "Synthetic Uninstalled VN"

    # Local patches do not add a visual novel that lacks the English 18+ flag.
    assert "900001" not in filtered
    assert "900002" not in filtered
    assert "907777" not in filtered
    assert "909999" not in filtered
    assert "900003" not in filtered

    # The cover prefetch pool runs on its own threads; wait for the hero request.
    end = time.time() + 5
    while time.time() < end and "905555" not in [
        c.args[0] for c in app_instance.cover_manager.download_hero.call_args_list
    ]:
        app_instance.update()
        time.sleep(0.01)
    hero_ids = [c.args[0] for c in app_instance.cover_manager.download_hero.call_args_list]
    assert "905555" in hero_ids


def test_refresh_data_matches_scan_games(app_instance, tmp_path):
    """The desktop window and the daemon accept and reject the same app ids."""
    games = {
        "0": {"name": "Steam App #0", "path": "", "is_installed": False},
        "900010": {"name": "Ordinary Game", "path": "", "is_installed": False},
        "900077": {"name": "Steam App #900077", "path": "", "is_installed": False},
        "900088": {
            "name": "VN Patch Manager",
            "path": str(tmp_path),
            "is_installed": True,
            "is_non_steam": True,
        },
        "900099": {
            "name": "My Shortcut",
            "path": str(tmp_path),
            "is_installed": True,
            "is_non_steam": True,
        },
        "900100": {
            "name": "Synthetic Catalog Novel",
            "path": str(tmp_path),
            "is_installed": True,
            "is_non_steam": True,
        },
    }
    vndb = {
        "900077": {
            "is_vn": True,
            "has_18plus_en_patch": True,
            "vn_title": "Synthetic Catalog Novel",
            "steam_title": "Synthetic Catalog Novel",
        },
        "900010": {"is_vn": False},
    }
    app_instance.steam_scanner.get_installed_games = MagicMock(return_value={})
    app_instance.steam_scanner.get_owned_games = MagicMock(return_value=games)
    app_instance.repo.refresh_patches = MagicMock()
    app_instance.repo.available_patches = {
        "900010": {"steam_app_id": "900010", "game_name": "Ordinary Game", "actions": []},
    }
    app_instance.vndb_scanner.bundled_db = vndb
    app_instance.vndb_scanner.cache = {}
    app_instance.vndb_scanner.sync_vndb_snapshot = MagicMock(return_value=False)
    app_instance.vndb_scanner.check_app_ids = MagicMock(return_value={})
    app_instance.cover_manager.download_cover = MagicMock(return_value=False)
    app_instance.cover_manager.download_hero = MagicMock(return_value=False)
    app_instance.config_manager.config["local_path"] = str(tmp_path)

    run_refresh(app_instance)

    desktop_ids = {str(aid) for aid in app_instance._all_supported_games}
    daemon_ids = set(app_instance.service.scan_games())
    assert desktop_ids == daemon_ids == {"900077", "900100"}


def test_refresh_data_strictly_excludes_natively_adult_and_non_patch_games(app_instance, tmp_path):
    # Game with generic 'patch' file
    generic_dir = tmp_path / "SyntheticGeneric"
    generic_dir.mkdir()
    (generic_dir / "patch").write_text("dummy")

    # Game with assets.rpa but natively 18+
    native_dir = tmp_path / "SyntheticNativeAdult"
    native_dir.mkdir()
    (native_dir / "game").mkdir()
    (native_dir / "game" / "assets.rpa").write_bytes(b"rpa data")

    owned = {
        "906440": {"name": "Synthetic Generic Game", "path": generic_dir, "is_installed": True},
        "901770": {"name": "Synthetic Natively Adult VN", "path": native_dir, "is_installed": True}
    }
    app_instance.steam_scanner.get_owned_games = MagicMock(return_value=owned)
    app_instance.steam_scanner.get_installed_games = MagicMock(return_value=owned)
    app_instance.repo.available_patches = {}
    app_instance.vndb_scanner.get_cached_vns = MagicMock(return_value={
        "906440": {"is_vn": False, "has_18plus_en_patch": False},
        "901770": {"is_vn": True, "has_18plus_en_patch": False}
    })
    app_instance.vndb_scanner.sync_vndb_snapshot = MagicMock(return_value=True)

    app_instance.config_manager.config["local_path"] = str(tmp_path)
    run_refresh(app_instance)
    assert "906440" not in app_instance._all_supported_games
    assert "901770" not in app_instance._all_supported_games


def test_populate_game_list_empty(app_instance):
    app_instance._populate_game_list({})
    assert "No patchable visual novels found" in app_instance.lbl_status.cget("text")


def test_populate_game_list_with_items_grid(app_instance, mock_steam_structure, mock_patch_repo):
    filtered_games = {
        "900001": {
            "name": "Synthetic VN Alpha",
            "path": mock_steam_structure["game1"]["path"],
            "library_path": mock_steam_structure["game1"]["library_path"]
        },
        "900002": {
            "name": "Synthetic VN Beta",
            "path": mock_steam_structure["game2"]["path"],
            "library_path": mock_steam_structure["game2"]["library_path"]
        }
    }

    # Mark Game 1 as having a repo patch, patched, and backed up
    app_instance.repo.available_patches = {"900001": mock_patch_repo["patch1_manifest"]}
    (mock_steam_structure["game1"]["path"] / ".patch_applied.json").write_text("{}")
    BackupManager.create_backup(mock_steam_structure["game1"]["path"], "900001", "Synthetic VN Alpha")

    app_instance.view_var.set("Posters")
    app_instance._populate_game_list(filtered_games)
    assert "Showing 2 of 2 Visual Novel(s)" in app_instance.lbl_status.cget("text")
    assert "2 Patchable VNs" in app_instance.lbl_stats.cget("text")

    cards = app_instance.scrollable_games.winfo_children()
    assert len(cards) == 2

    app_instance.open_game_detail("900001", filtered_games["900001"])
    texts = [button.cget("text") for button in app_instance._game_page._action_buttons]
    assert "Re-apply" in texts
    assert "Restore backup" in texts
    assert "Restore via Steam" in texts


def test_search_and_status_filtering(app_instance, mock_steam_structure):
    games = {
        "900001": {
            "name": "Synthetic VN Alpha",
            "path": mock_steam_structure["game1"]["path"],
            "library_path": mock_steam_structure["game1"]["library_path"]
        },
        "900002": {
            "name": "Synthetic VN Beta",
            "path": mock_steam_structure["game2"]["path"],
            "library_path": mock_steam_structure["game2"]["library_path"]
        },
        "900003": {
            "name": "Synthetic VN Gamma",
            "path": mock_steam_structure["game2"]["path"],
            "library_path": mock_steam_structure["game2"]["library_path"],
            "vndb": {
                "vn_id": "v90003",
                "has_18plus_en_patch": True,
                "vndb_url": "https://vndb.org/v90003"
            }
        }
    }

    # Mark Game 1 as patched
    (mock_steam_structure["game1"]["path"] / ".patch_applied.json").write_text("{}")
    BackupManager.create_backup(mock_steam_structure["game1"]["path"], "900001", "Synthetic VN Alpha")

    app_instance._populate_game_list(games)
    assert len(app_instance.scrollable_games.winfo_children()) == 3

    # 1. Test search query
    app_instance.search_var.set("alpha")
    app_instance._apply_filters_and_render()
    assert len(app_instance.scrollable_games.winfo_children()) == 1
    assert "Showing 1 of 3" in app_instance.lbl_status.cget("text")

    # 2. Test search no match
    app_instance.search_var.set("nonexistent game")
    app_instance._apply_filters_and_render()
    assert "Filter active: 0 matches" in app_instance.lbl_status.cget("text")

    # Reset search
    app_instance.search_var.set("")
    app_instance._apply_filters_and_render()

    # 3. Test Filter: Patch Available
    app_instance.filter_var.set("Patch Available")
    app_instance._apply_filters_and_render()
    assert len(app_instance.scrollable_games.winfo_children()) == 1

    # 4. Test Filter: Patched
    app_instance.filter_var.set("Patched")
    app_instance._apply_filters_and_render()
    assert len(app_instance.scrollable_games.winfo_children()) == 1

    # 5. Test Filter: Missing 18+ (VNDB)
    app_instance.filter_var.set("Missing 18+ (VNDB)")
    app_instance._apply_filters_and_render()
    assert len(app_instance.scrollable_games.winfo_children()) == 1

    # 6. Test Filter: Backed Up
    app_instance.filter_var.set("Backed Up")
    app_instance._apply_filters_and_render()
    assert len(app_instance.scrollable_games.winfo_children()) == 1


def test_search_debouncing(app_instance):
    with patch.object(app_instance, "after") as mock_after, \
         patch.object(app_instance, "after_cancel") as mock_cancel:
        mock_after.return_value = "job_123"
        app_instance._on_search_changed()
        mock_after.assert_called_once_with(60, app_instance._apply_filters_and_render)

        # Triggering again should cancel the previous job
        app_instance._search_debounce_job = "job_123"
        app_instance._on_search_changed()
        mock_cancel.assert_called_once_with("job_123")
        assert mock_after.call_count == 2


def test_typing_in_the_search_box_filters_once(app_instance, mock_steam_structure):
    games = {
        f"90000{n}": {"name": name, "path": mock_steam_structure["game1"]["path"], "is_installed": True}
        for n, name in enumerate(("Synthetic Alpha", "Synthetic Beta"))
    }
    app_instance._populate_game_list(games)
    app_instance.update()
    assert len(app_instance._card_entries) == 2
    with patch.object(
        app_instance, "_apply_filters_and_render", wraps=app_instance._apply_filters_and_render
    ) as render:
        for typed in ("b", "be", "bet", "beta"):
            app_instance.search_var.set(typed)
        render.assert_not_called()
        end = time.monotonic() + 5
        while len(app_instance._card_entries) != 1 and time.monotonic() < end:
            app_instance.update()
        render.assert_called_once()
    assert [entry["app_id"] for entry in app_instance._card_entries] == ["900001"]


def test_library_sorting_modes(app_instance, mock_steam_structure):
    games = {
        "900300": {
            "name": "Synthetic VN Medium",
            "path": mock_steam_structure["game2"]["path"],
            "library_path": mock_steam_structure["game2"]["library_path"],
            "is_installed": True,
            "vndb": {"rating": 8.6, "votecount": 9000, "has_18plus_en_patch": False}
        },
        "900100": {
            "name": "Synthetic VN Soaring",
            "path": "",
            "library_path": "",
            "is_installed": False,
            "vndb": {"rating": 8.1, "votecount": 4123, "has_18plus_en_patch": True}
        },
        "900200": {
            "name": "Synthetic VN Zenith",
            "path": mock_steam_structure["game1"]["path"],
            "library_path": mock_steam_structure["game1"]["library_path"],
            "is_installed": True,
            "vndb": {"rating": 6.5, "votecount": 120, "has_18plus_en_patch": False}
        }
    }
    app_instance.repo.available_patches = {"900200": {}} # Game 900200 has local patch
    app_instance.view_var.set("List")
    app_instance._all_supported_games = games

    # Helper to extract card titles in rendered (grid row) order. Cards that
    # survive a rebuild are re-gridded, so creation order is not screen order.
    def get_rendered_titles():
        cards = sorted(
            app_instance.scrollable_games.winfo_children(),
            key=lambda card: int(card.grid_info()["row"]),
        )
        titles = []
        for card in cards:
            for child in card.winfo_children():
                if isinstance(child, ctk.CTkLabel) and str(child.cget("text")).startswith("Synthetic"):
                    titles.append(child.cget("text"))
        return titles

    # 1. Test Sort: Title (A-Z)
    app_instance.sort_var.set("Title (A-Z)")
    app_instance._apply_filters_and_render()
    assert get_rendered_titles() == ["Synthetic VN Medium", "Synthetic VN Soaring", "Synthetic VN Zenith"]

    # 2. Test Sort: Title (Z-A)
    app_instance.sort_var.set("Title (Z-A)")
    app_instance._apply_filters_and_render()
    assert get_rendered_titles() == ["Synthetic VN Zenith", "Synthetic VN Soaring", "Synthetic VN Medium"]

    # 3. Test Sort: VNDB Rating (Highest First)
    app_instance.sort_var.set("VNDB Rating")
    app_instance._apply_filters_and_render()
    assert get_rendered_titles() == ["Synthetic VN Medium", "Synthetic VN Soaring", "Synthetic VN Zenith"]

    # 4. Test Sort: Status Priority (Available Local Patch -> Missing 18+ VNDB -> Other)
    app_instance.sort_var.set("Status Priority")
    app_instance._apply_filters_and_render()
    assert get_rendered_titles() == ["Synthetic VN Zenith", "Synthetic VN Soaring", "Synthetic VN Medium"]

    # 5. Test Sort: Installed First
    app_instance.sort_var.set("Installed First")
    app_instance._apply_filters_and_render()
    assert get_rendered_titles() == ["Synthetic VN Medium", "Synthetic VN Zenith", "Synthetic VN Soaring"]


def test_vndb_missing_18plus_patch_card_and_link(app_instance, mock_steam_structure):
    games = {
        "900004": {
            "name": "Synthetic VN Delta",
            "path": mock_steam_structure["game2"]["path"],
            "library_path": mock_steam_structure["game2"]["library_path"],
            "vndb": {
                "vn_id": "v90004",
                "vn_title": "Synthetic VN Delta: Wings of Destiny",
                "vndb_url": "https://vndb.org/v90004",
                "has_18plus_en_patch": True
            }
        }
    }

    app_instance.view_var.set("Grid")
    app_instance._populate_game_list(games)

    cards = app_instance.scrollable_games.winfo_children()
    assert len(cards) == 1

    def find_buttons(widget):
        btns = []
        for child in widget.winfo_children():
            if isinstance(child, ctk.CTkButton):
                btns.append(child)
            btns.extend(find_buttons(child))
        return btns

    app_instance.open_game_detail("900004", games["900004"])
    vndb_btn = next(b for b in app_instance._game_page._action_buttons if b.cget("text") == "Open on VNDB")

    with patch("vnpatchmanager.gui.links.webbrowser.open") as mock_open, \
         patch("vnpatchmanager.gui.links.SteamOSHelper.is_game_mode", return_value=False):
        vndb_btn.invoke()
        mock_open.assert_called_once_with("https://vndb.org/v90004")


def test_uninstalled_game_badges_and_actions(app_instance):
    uninstalled_game = {
        "900005": {
            "name": "Synthetic VN Epsilon",
            "path": "",
            "library_path": "",
            "is_installed": False,
            "vndb": {
                "vn_id": "v90005",
                "vn_title": "Synthetic VN Epsilon",
                "vndb_url": "https://vndb.org/v90005",
                "has_18plus_en_patch": True
            }
        }
    }

    app_instance.view_var.set("Grid")
    app_instance._populate_game_list(uninstalled_game)

    cards = app_instance.scrollable_games.winfo_children()
    assert len(cards) == 1

    # Check for "Not Installed" label
    def find_labels(widget):
        lbls = []
        for child in widget.winfo_children():
            if isinstance(child, ctk.CTkLabel):
                lbls.append(child)
            lbls.extend(find_labels(child))
        return lbls

    from vnpatchmanager.gui.theme import COLOR_TEXT_MUTED
    title = next(lbl for lbl in find_labels(cards[0]) if lbl.cget("text") == "Synthetic VN Epsilon")
    assert title.cget("text_color") == COLOR_TEXT_MUTED

    # Test that run_patch on uninstalled game warns and aborts
    with patch("vnpatchmanager.gui.dialogs.notify") as mock_warn:
        app_instance.run_patch(uninstalled_game["900005"], {})
        mock_warn.assert_called_once()
        assert "Cannot patch" in app_instance.lbl_status.cget("text")

    # Test run_rollback on uninstalled game warns and aborts
    with patch("vnpatchmanager.gui.dialogs.notify") as mock_warn:
        app_instance.run_rollback(uninstalled_game["900005"])
        mock_warn.assert_called_once()

    # Test run_steam_restore on uninstalled game warns and aborts
    with patch("vnpatchmanager.gui.dialogs.notify") as mock_warn:
        app_instance.run_steam_restore(uninstalled_game["900005"], {})
        mock_warn.assert_called_once()


def test_view_mode_toggle(app_instance, mock_steam_structure):
    games = {
        "900001": {
            "name": "Synthetic VN Alpha",
            "path": mock_steam_structure["game1"]["path"],
            "library_path": mock_steam_structure["game1"]["library_path"]
        }
    }
    app_instance._populate_game_list(games)

    # Switch to List View
    app_instance.view_var.set("List")
    app_instance._apply_filters_and_render()
    list_rows = app_instance.scrollable_games.winfo_children()
    assert len(list_rows) == 1

    # Switch back to Grid View
    app_instance.view_var.set("Grid")
    app_instance._apply_filters_and_render()
    grid_cards = app_instance.scrollable_games.winfo_children()
    assert len(grid_cards) == 1


def test_run_patch_success(app_instance, mock_steam_structure, mock_patch_repo):
    game_data = {
        "name": "Synthetic VN Alpha",
        "path": mock_steam_structure["game1"]["path"],
        "library_path": mock_steam_structure["game1"]["library_path"]
    }
    patch_data = mock_patch_repo["patch1_manifest"]

    def sync_thread(target, daemon=None):
        target()
        return MagicMock()

    with patch("threading.Thread", side_effect=sync_thread), \
         patch.object(PatchExecutionEngine, "apply_patch", return_value=True) as mock_apply, \
         patch.object(app_instance, "after") as mock_after:
        app_instance.run_patch(game_data, patch_data)
        mock_apply.assert_called_once()
        mock_after.assert_called_once_with(2000, app_instance._refresh_after_action)
    # The right patch went to the right game, and the window says so and is free again.
    game, applied = mock_apply.call_args.args[:2]
    assert game["path"] == game_data["path"] and applied["actions"] == patch_data["actions"]
    assert "Patched Synthetic VN Alpha." in app_instance.lbl_status.cget("text")
    assert not app_instance._mutation_in_flight


def test_run_patch_failure(app_instance, mock_steam_structure, mock_patch_repo):
    game_data = {
        "name": "Synthetic VN Alpha",
        "path": mock_steam_structure["game1"]["path"],
        "library_path": mock_steam_structure["game1"]["library_path"]
    }
    patch_data = mock_patch_repo["patch1_manifest"]

    def sync_thread(target, daemon=None):
        target()
        return MagicMock()

    with patch("threading.Thread", side_effect=sync_thread), \
         patch.object(PatchExecutionEngine, "apply_patch", side_effect=Exception("Failed patch")):
        app_instance.run_patch(game_data, patch_data)
        app_instance.update()
        status = app_instance.lbl_status.cget("text")
        assert "Patch Failed" in status
        assert "Failed patch" in status
        assert "See ~/.local/share/vnpm/vnpm.log." in status
        (dialog,) = dialogs.open_dialogs(app_instance)
        assert dialog.title == "Patch Failed"
        assert not app_instance._mutation_in_flight


def test_run_patch_failure_on_a_tty_points_at_the_terminal(app_instance, mock_steam_structure, mock_patch_repo):
    game_data = {
        "name": "Synthetic VN Alpha",
        "path": mock_steam_structure["game1"]["path"],
        "library_path": mock_steam_structure["game1"]["library_path"],
    }
    patch_data = mock_patch_repo["patch1_manifest"]
    fake_out = MagicMock()
    fake_out.isatty.return_value = True

    def sync_thread(target, daemon=None):
        target()
        return MagicMock()

    with patch("threading.Thread", side_effect=sync_thread), \
         patch.object(PatchExecutionEngine, "apply_patch", side_effect=Exception("Failed patch")), \
         patch("vnpatchmanager.gui.app_window.sys.stdout", fake_out):
        app_instance.run_patch(game_data, patch_data)
        app_instance.update()
        status = app_instance.lbl_status.cget("text")
        assert "Failed patch" in status
        assert "Check the terminal." in status
        assert "vnpm.log" not in status


def test_second_apply_does_not_start_another_call(app_instance, mock_steam_structure, mock_patch_repo):
    game_data = {
        "name": "Synthetic VN Alpha",
        "path": mock_steam_structure["game1"]["path"],
        "is_installed": True,
    }
    patch_data = mock_patch_repo["patch1_manifest"]
    started = threading.Event()
    release = threading.Event()

    def hang(*args, **kwargs):
        started.set()
        release.wait(5)
        return {"success": True, "logs": []}

    with patch.object(app_instance, "refresh_data"), \
         patch.object(app_instance.service, "apply_patch", side_effect=hang) as mock_apply:
        app_instance.run_patch(game_data, patch_data)
        assert started.wait(2)
        app_instance.run_patch(game_data, patch_data)
        assert mock_apply.call_count == 1
        release.set()
        deadline = time.time() + 2
        while app_instance._mutation_in_flight and time.time() < deadline:
            time.sleep(0.01)
        assert app_instance._mutation_in_flight is False
        assert mock_apply.call_count == 1


def test_run_rollback_success(app_instance, mock_steam_structure):
    game_data = {
        "name": "Synthetic VN Alpha",
        "path": mock_steam_structure["game1"]["path"],
        "library_path": mock_steam_structure["game1"]["library_path"]
    }

    def sync_thread(target, daemon=None):
        target()
        return MagicMock()

    with patch("threading.Thread", side_effect=sync_thread), \
         patch.object(PatchExecutionEngine, "rollback_patch", return_value=True) as mock_rollback:
        app_instance.run_rollback(game_data)
        mock_rollback.assert_called_once()


def test_run_rollback_failure(app_instance, mock_steam_structure):
    game_data = {
        "name": "Synthetic VN Alpha",
        "path": mock_steam_structure["game1"]["path"],
        "library_path": mock_steam_structure["game1"]["library_path"]
    }

    def sync_thread(target, daemon=None):
        target()
        return MagicMock()

    with patch("threading.Thread", side_effect=sync_thread), \
         patch.object(PatchExecutionEngine, "rollback_patch", side_effect=Exception("Rollback error")):
        app_instance.run_rollback(game_data)
        app_instance.update()
        status = app_instance.lbl_status.cget("text")
        assert "Rollback Failed" in status
        assert "Rollback error" in status
        assert "See ~/.local/share/vnpm/vnpm.log." in status


def _sync_thread(target, daemon=None):
    target()
    return MagicMock()


def _mismatch(*_args, **kwargs):
    from vnpatchmanager.exceptions import BackupBuildMismatchError

    if kwargs.get("allow_build_mismatch"):
        return True
    raise BackupBuildMismatchError("Steam updated this game", "111", "222")


def test_run_rollback_build_mismatch_offers_restore_via_steam(app_instance, mock_steam_structure):
    game_data = {
        "name": "Sample VN",
        "path": mock_steam_structure["game1"]["path"],
        "library_path": mock_steam_structure["game1"]["library_path"],
        "steam_app_id": "900001",
    }
    from vnpatchmanager.gui import dialogs

    with patch("threading.Thread", side_effect=_sync_thread), \
         patch.object(PatchExecutionEngine, "rollback_patch", side_effect=_mismatch) as rollback, \
         patch.object(app_instance, "run_steam_restore") as steam_restore:
        app_instance.run_rollback(game_data)
        asked = dialogs.open_dialogs(app_instance)
        assert len(asked) == 1
        body = asked[0].card.winfo_children()[1].cget("text")
        asked[0].press("Restore via Steam")

    assert rollback.call_count == 1
    assert rollback.call_args.kwargs["allow_build_mismatch"] is False
    assert "backup build 111, installed build 222" in body
    steam_restore.assert_called_once_with(game_data)
    assert app_instance._mutation_in_flight is False


def test_run_rollback_build_mismatch_restores_only_after_explicit_confirm(app_instance, mock_steam_structure):
    game_data = {
        "name": "Sample VN",
        "path": mock_steam_structure["game1"]["path"],
        "library_path": mock_steam_structure["game1"]["library_path"],
        "steam_app_id": "900001",
    }
    from vnpatchmanager.gui import dialogs

    # Declined Steam, then confirmed restoring the older backup.
    with patch("threading.Thread", side_effect=_sync_thread), \
         patch.object(PatchExecutionEngine, "rollback_patch", side_effect=_mismatch) as rollback, \
         patch.object(app_instance, "run_steam_restore") as steam_restore:
        app_instance.run_rollback(game_data)
        dialogs.open_dialogs(app_instance)[-1].press("Restore older backup…")
        dialogs.open_dialogs(app_instance)[-1].press("Restore anyway")

    steam_restore.assert_not_called()
    assert [c.kwargs["allow_build_mismatch"] for c in rollback.call_args_list] == [False, True]
    # Game actions wait for the rescan that follows a finished restore.
    assert app_instance._rescan_pending is True
    app_instance._rescan_finished(refreshed=False)

    # Declined both: nothing else runs.
    with patch("threading.Thread", side_effect=_sync_thread), \
         patch.object(PatchExecutionEngine, "rollback_patch", side_effect=_mismatch) as rollback, \
         patch.object(app_instance, "run_steam_restore") as steam_restore:
        app_instance.run_rollback(game_data)
        dialogs.open_dialogs(app_instance)[-1].press("Restore older backup…")
        dialogs.open_dialogs(app_instance)[-1].press("Cancel")

    assert dialogs.open_dialogs(app_instance) == []
    steam_restore.assert_not_called()
    assert rollback.call_count == 1
    assert "older Steam build" in app_instance.lbl_status.cget("text")


def test_run_steam_restore_success(app_instance, mock_steam_structure):
    game_data = {
        "name": "Synthetic VN Alpha",
        "path": mock_steam_structure["game1"]["path"],
        "library_path": mock_steam_structure["game1"]["library_path"],
        "steam_app_id": "900001"
    }

    def sync_thread(target, daemon=None):
        target()
        return MagicMock()

    with patch("threading.Thread", side_effect=sync_thread), \
         patch.object(PatchExecutionEngine, "restore_via_steam", return_value=True) as mock_steam_restore:
        app_instance.run_steam_restore(game_data, None)
        mock_steam_restore.assert_called_once()


def test_run_steam_restore_failure(app_instance, mock_steam_structure):
    game_data = {
        "name": "Synthetic VN Alpha",
        "path": mock_steam_structure["game1"]["path"],
        "library_path": mock_steam_structure["game1"]["library_path"],
        "steam_app_id": "900001"
    }

    def sync_thread(target, daemon=None):
        target()
        return MagicMock()

    with patch("threading.Thread", side_effect=sync_thread), \
         patch.object(PatchExecutionEngine, "restore_via_steam", side_effect=Exception("Steam error")):
        app_instance.run_steam_restore(game_data, None)
        app_instance.update()
        status = app_instance.lbl_status.cget("text")
        assert "Steam Restore Failed" in status
        assert "Steam error" in status
        assert "See ~/.local/share/vnpm/vnpm.log." in status


def test_run_steam_restore_single_argument_and_codec_fix(app_instance, mock_steam_structure):
    """Tests run_steam_restore with 1 argument, fallback resolution, and run_codec_fix alias."""
    game_data = {
        "name": "Synthetic VN Alpha",
        "path": mock_steam_structure["game1"]["path"],
        "library_path": mock_steam_structure["game1"]["library_path"],
        "steam_app_id": "900001",
    }

    def sync_thread(target, daemon=None):
        target()
        return MagicMock()

    with patch("threading.Thread", side_effect=sync_thread), \
         patch.object(PatchExecutionEngine, "restore_via_steam", return_value=True) as mock_steam_restore:
        # Call with 1 positional argument only (the exact failure case the user experienced)
        app_instance.run_steam_restore(game_data)
        mock_steam_restore.assert_called_once()
        assert game_data.get("steam_app_id") == "900001"

    # Test resolution of steam_app_id when missing in game_data
    game_data_no_id = {
        "name": "Synthetic VN Alpha",
        "path": mock_steam_structure["game1"]["path"],
        "library_path": mock_steam_structure["game1"]["library_path"],
    }
    app_instance._all_supported_games = {"900001": game_data_no_id}
    # Game actions wait for the rescan that follows a finished restore.
    assert app_instance._rescan_pending is True
    app_instance._rescan_finished(refreshed=False)
    with patch("threading.Thread", side_effect=sync_thread), \
         patch.object(PatchExecutionEngine, "restore_via_steam", return_value=True) as mock_steam_restore:
        app_instance.run_steam_restore(game_data_no_id)
        # The resolved id reaches the engine in a copy; the caller's dict is untouched.
        assert mock_steam_restore.call_args.args[0]["steam_app_id"] == "900001"
        assert "steam_app_id" not in game_data_no_id

    # Test run_codec_fix convenience alias delegates to run_fix_video
    with patch.object(app_instance, "run_fix_video") as mock_fix_video:
        app_instance.run_codec_fix(game_data)
        mock_fix_video.assert_called_once_with("900001", game_data)


def test_ui_button_presence_all_vn_states(app_instance, mock_steam_structure, mock_patch_repo):
    """Regression test ensuring action buttons (Apply, Restore, VNDB Link) are ALWAYS packed across all VN states."""
    app_instance.repo.available_patches = {
        "900001": mock_patch_repo["patch1_manifest"],
        "900002": mock_patch_repo["patch2_manifest"]
    }

    games = {
        # 1. Uninstalled VN with 18+ patch on VNDB
        "900004": {
            "name": "Synthetic VN Delta",
            "path": "",
            "library_path": "",
            "is_installed": False,
            "vndb": {
                "vn_id": "v90004",
                "vn_title": "Synthetic VN Delta: Wings of Destiny",
                "has_18plus_en_patch": True,
                "vndb_url": "https://vndb.org/v90004"
            }
        },
        # 2. Installed VN with patch available locally
        "900001": {
            "name": "Synthetic VN Alpha",
            "path": mock_steam_structure["game1"]["path"],
            "library_path": mock_steam_structure["game1"]["library_path"],
            "is_installed": True,
            "vndb": {"vn_id": "v90001", "has_18plus_en_patch": True}
        },
        # 3. Installed & Patched VN with clean backup
        "900002": {
            "name": "Synthetic VN Beta",
            "path": mock_steam_structure["game2"]["path"],
            "library_path": mock_steam_structure["game2"]["library_path"],
            "is_installed": True,
            "vndb": {"vn_id": "v90002", "has_18plus_en_patch": False}
        }
    }

    # Mark 900002 as patched and create backup
    BackupManager.create_backup(mock_steam_structure["game2"]["path"], "900002", "Synthetic VN Beta")
    (mock_steam_structure["game2"]["path"] / ".patch_applied.json").write_text("{}")

    def find_buttons(widget):
        btns = []
        if isinstance(widget, ctk.CTkButton):
            btns.append(widget)
        for child in widget.winfo_children():
            btns.extend(find_buttons(child))
        return btns

    def get_card_button_map(container):
        result = {}
        for card in container.winfo_children():
            # Find labels to identify card
            title = ""
            for widget in card.winfo_children():
                if isinstance(widget, ctk.CTkFrame):
                    for sub in widget.winfo_children():
                        if isinstance(sub, ctk.CTkLabel) and sub.cget("text") in ("Synthetic VN Delta", "Synthetic VN Alpha", "Synthetic VN Beta"):
                            title = sub.cget("text")
                            break
            if not title:
                for widget in card.winfo_children():
                    if isinstance(widget, ctk.CTkLabel) and widget.cget("text") in ("Synthetic VN Delta", "Synthetic VN Alpha", "Synthetic VN Beta"):
                        title = widget.cget("text")
                        break
            btns = [b.cget("text") for b in find_buttons(card)]
            if title:
                result[title] = btns
        return result

    app_instance.view_var.set("Posters")
    app_instance._populate_game_list(games)
    app_instance.update()
    assert len(app_instance.scrollable_games.winfo_children()) == 3

    def page_texts(app_id):
        app_instance.open_game_detail(app_id, games[app_id])
        return [button.cget("text") for button in app_instance._game_page._action_buttons]

    delta = page_texts("900004")
    assert "Get the patch" in delta
    assert "Open on VNDB" in delta

    alpha = page_texts("900001")
    assert "Apply patch" in alpha

    beta = page_texts("900002")
    assert "Re-apply" in beta
    assert "Restore backup" in beta
    assert "Restore via Steam" in beta

    app_instance.view_var.set("List")
    app_instance._close_game_page()
    app_instance._apply_filters_and_render()
    app_instance.update()
    assert len(app_instance.scrollable_games.winfo_children()) == 3


def test_the_library_and_its_cards_use_the_theme(app_instance, mock_steam_structure):
    """The library has the canvas colour; a card is raised, and more so with the focus."""
    games = {
        "900001": {
            "name": "Synthetic VN Alpha",
            "path": mock_steam_structure["game1"]["path"],
            "library_path": mock_steam_structure["game1"]["library_path"],
            "is_installed": True
        }
    }
    app_instance.view_var.set("Grid")
    app_instance._populate_game_list(games)
    app_instance.update()

    assert app_instance.scrollable_games.cget("fg_color") == theme.COLOR_CANVAS

    cards = app_instance.scrollable_games.winfo_children()
    assert len(cards) == 1
    card = cards[0]
    assert card.cget("fg_color") == theme.COLOR_ELEVATION_3
    assert card.cget("border_color") == theme.COLOR_BORDER_FOCUSED
    assert card.cget("border_width") == 2

    app_instance._focused_zone = "CHIPS"
    app_instance._apply_focus_visuals()
    assert card.cget("fg_color") == theme.COLOR_ELEVATION_2
    assert card.cget("border_color") == theme.COLOR_BORDER_2
    assert card.cget("border_width") == 1


def test_multi_field_search_indexing(app_instance, mock_steam_structure):
    """Verifies in-memory multi-field search against Steam title, VNDB title, Steam AppID, and VNDB ID."""
    games = {
        "900004": {
            "name": "Synthetic VN Delta",
            "path": "",
            "library_path": "",
            "is_installed": False,
            "vndb": {
                "vn_id": "v90004",
                "vn_title": "Synthetic VN Delta: Wings of Destiny",
                "has_18plus_en_patch": True
            }
        },
        "900001": {
            "name": "Synthetic VN Alpha",
            "path": mock_steam_structure["game1"]["path"],
            "library_path": mock_steam_structure["game1"]["library_path"],
            "is_installed": True,
            "vndb": {
                "vn_id": "v90001",
                "vn_title": "Synthetic Visual Novel: Blue Moon",
                "has_18plus_en_patch": False
            }
        }
    }
    app_instance._populate_game_list(games)
    app_instance.update()

    # 1. Search by Steam Title
    app_instance.search_var.set("delta")
    app_instance._apply_filters_and_render()
    assert len(app_instance.scrollable_games.winfo_children()) == 1

    # 2. Search by VNDB Romaji/Alternative Title
    app_instance.search_var.set("destiny")
    app_instance._apply_filters_and_render()
    assert len(app_instance.scrollable_games.winfo_children()) == 1

    # 3. Search by Steam AppID
    app_instance.search_var.set("900004")
    app_instance._apply_filters_and_render()
    assert len(app_instance.scrollable_games.winfo_children()) == 1

    # 4. Search by VNDB ID
    app_instance.search_var.set("v90004")
    app_instance._apply_filters_and_render()
    assert len(app_instance.scrollable_games.winfo_children()) == 1

    # 5. Clear Search
    app_instance.search_var.set("")
    app_instance._apply_filters_and_render()
    assert len(app_instance.scrollable_games.winfo_children()) == 2


def test_controller_card_navigation_and_visual_focus(app_instance, mock_steam_structure):
    games = {
        "900001": {
            "name": "Synthetic VN Alpha",
            "path": mock_steam_structure["game1"]["path"],
            "library_path": mock_steam_structure["game1"]["library_path"],
            "is_installed": True
        },
        "900002": {
            "name": "Synthetic VN Beta",
            "path": mock_steam_structure["game2"]["path"],
            "library_path": mock_steam_structure["game2"]["library_path"],
            "is_installed": True
        }
    }
    app_instance.view_var.set("Grid")
    app_instance._populate_game_list(games)
    app_instance.update()

    # Initial focus should be on card 0
    app_instance._focused_zone = "LIBRARY"
    app_instance._focused_card_idx = 0
    app_instance._focused_btn_idx = -1
    app_instance._apply_focus_visuals()

    assert len(app_instance._card_entries) == 2
    card0 = app_instance._card_entries[0]["card"]
    card1 = app_instance._card_entries[1]["card"]

    assert card0.cget("border_width") == 2
    assert card0.cget("border_color") == theme.COLOR_BORDER_FOCUSED
    assert card0.cget("fg_color") == theme.COLOR_ELEVATION_3

    assert card1.cget("border_width") == 1
    assert card1.cget("border_color") == theme.COLOR_BORDER_2
    assert card1.cget("fg_color") == theme.COLOR_ELEVATION_2

    # Move Right -> Focus moves to card 1
    from vnpatchmanager.controller_manager import ACTION_RIGHT, ACTION_LEFT, ACTION_UP
    app_instance._handle_controller_action(ACTION_RIGHT)
    assert app_instance._focused_card_idx == 1
    assert card1.cget("border_width") == 2
    assert card1.cget("border_color") == theme.COLOR_BORDER_FOCUSED

    app_instance._handle_controller_action(ACTION_LEFT)
    assert app_instance._focused_card_idx == 0

    app_instance._handle_controller_action(ACTION_UP)
    assert app_instance._focused_zone == "CHIPS"
    assert app_instance._chip_buttons[0].cget("border_width") == 2
    assert app_instance._chip_buttons[0].cget("border_color") == theme.COLOR_BORDER_FOCUSED_ON_LIGHT


def test_controller_search_bar_osk_trigger(app_instance, mock_steam_structure):
    from vnpatchmanager.controller_manager import ACTION_SEARCH
    from vnpatchmanager.steamos_helper import SteamOSHelper

    with patch.object(SteamOSHelper, "show_onscreen_keyboard") as mock_osk:
        # Trigger quick search via Y button action
        app_instance._handle_controller_action(ACTION_SEARCH)
        assert app_instance._focused_zone == "HEADER"
        assert app_instance._focused_header_idx == 0
        mock_osk.assert_called_once()


def test_controller_bumper_tab_switching(app_instance):
    from vnpatchmanager.controller_manager import ACTION_NEXT_TAB, ACTION_PREV_TAB

    assert app_instance.filter_var.get() == "all"
    app_instance._handle_controller_action(ACTION_NEXT_TAB)
    assert app_instance.filter_var.get() == "ready"
    assert app_instance._focused_zone == "CHIPS"

    app_instance._handle_controller_action(ACTION_PREV_TAB)
    assert app_instance.filter_var.get() == "all"
    assert app_instance._focused_zone == "CHIPS"


def test_controller_quick_action_x_button(app_instance, mock_steam_structure, mock_patch_repo):
    from vnpatchmanager.controller_manager import ACTION_QUICK_ACTION, ACTION_RIGHT, ACTION_SELECT

    app_instance.repo.available_patches = {"900001": mock_patch_repo["patch1_manifest"]}
    games = {
        "900001": {
            "name": "Synthetic VN Alpha",
            "path": mock_steam_structure["game1"]["path"],
            "library_path": mock_steam_structure["game1"]["library_path"],
            "is_installed": True
        }
    }
    app_instance.view_var.set("Grid")
    app_instance._populate_game_list(games)
    app_instance.update()

    with patch.object(app_instance, "run_patch") as mock_run:
        app_instance._handle_controller_action(ACTION_QUICK_ACTION)
        # X opens the game page with a confirm; nothing is applied yet.
        mock_run.assert_not_called()
        assert app_instance._game_page is not None
        assert app_instance._game_page.confirming
        assert app_instance._focused_zone == "CONFIRM"
        app_instance._handle_controller_action(ACTION_RIGHT)
        app_instance._handle_controller_action(ACTION_SELECT)
        mock_run.assert_called_once()


def test_gui_run_patch_uninstalled_and_execution_flows(app_instance, mock_steam_structure, mock_patch_repo):
    from vnpatchmanager.patch_execution import PatchExecutionEngine

    # 1. Uninstalled Game -> Warning
    uninstalled_game = {"name": "Uninstalled VN", "path": "", "is_installed": False}
    with patch("vnpatchmanager.gui.dialogs.notify") as mock_warn:
        app_instance.run_patch(uninstalled_game, {})
        mock_warn.assert_called_once()
        assert "Game not installed" in app_instance.lbl_status.cget("text")

    # 2. Installed Game -> Background Thread Success
    installed_game = {
        "name": "Synthetic VN Alpha",
        "path": str(mock_steam_structure["game1"]["path"]),
        "is_installed": True
    }
    patch_data = mock_patch_repo["patch1_manifest"]

    with patch.object(PatchExecutionEngine, "apply_patch") as mock_apply:
        app_instance.run_patch(installed_game, patch_data)
        pump(app_instance, lambda: not jobs.busy(app_instance))
        mock_apply.assert_called_once()
    # Game actions wait for the rescan that follows a finished apply.
    app_instance._rescan_finished(refreshed=False)

    # 3. Installed Game -> Background Thread Exception
    with patch.object(PatchExecutionEngine, "apply_patch", side_effect=RuntimeError("Disk full")):
        app_instance.run_patch(installed_game, patch_data)
        pump(app_instance, lambda: not jobs.busy(app_instance))
        status = app_instance.lbl_status.cget("text")
        assert "Patch Failed" in status
        assert "Disk full" in status
        assert "See ~/.local/share/vnpm/vnpm.log." in status


def test_gui_run_rollback_uninstalled_and_execution_flows(app_instance, mock_steam_structure):
    from vnpatchmanager.patch_execution import PatchExecutionEngine

    # 1. Uninstalled Game -> Warning
    uninstalled_game = {"name": "Uninstalled VN", "path": "", "is_installed": False}
    with patch("vnpatchmanager.gui.dialogs.notify") as mock_warn:
        app_instance.run_rollback(uninstalled_game)
        mock_warn.assert_called_once()

    # 2. Installed Game -> Success
    installed_game = {
        "name": "Synthetic VN Alpha",
        "path": str(mock_steam_structure["game1"]["path"]),
        "is_installed": True
    }
    with patch.object(PatchExecutionEngine, "rollback_patch") as mock_rb:
        app_instance.run_rollback(installed_game)
        pump(app_instance, lambda: not jobs.busy(app_instance))
        mock_rb.assert_called_once()
    # Game actions wait for the rescan that follows a finished restore.
    app_instance._rescan_finished(refreshed=False)

    # 3. Installed Game -> Exception
    with patch.object(PatchExecutionEngine, "rollback_patch", side_effect=RuntimeError("Rollback error")):
        app_instance.run_rollback(installed_game)
        pump(app_instance, lambda: not jobs.busy(app_instance))
        status = app_instance.lbl_status.cget("text")
        assert "Rollback Failed" in status
        assert "Rollback error" in status
        assert "See ~/.local/share/vnpm/vnpm.log." in status


def test_gui_run_steam_restore_uninstalled_and_execution_flows(app_instance, mock_steam_structure):
    from vnpatchmanager.patch_execution import PatchExecutionEngine

    # 1. Uninstalled Game -> Warning
    uninstalled_game = {"name": "Uninstalled VN", "path": "", "is_installed": False}
    with patch("vnpatchmanager.gui.dialogs.notify") as mock_warn:
        app_instance.run_steam_restore(uninstalled_game, {})
        mock_warn.assert_called_once()

    # 2. Installed Game -> Success
    installed_game = {
        "name": "Synthetic VN Alpha",
        "path": str(mock_steam_structure["game1"]["path"]),
        "is_installed": True
    }
    with patch.object(PatchExecutionEngine, "restore_via_steam") as mock_sr:
        app_instance.run_steam_restore(installed_game, {})
        pump(app_instance, lambda: not jobs.busy(app_instance))
        mock_sr.assert_called_once()
    # Game actions wait for the rescan that follows a finished restore.
    app_instance._rescan_finished(refreshed=False)

    # 3. Installed Game -> Exception
    with patch.object(PatchExecutionEngine, "restore_via_steam", side_effect=RuntimeError("Steam API failed")):
        app_instance.run_steam_restore(installed_game, {})
        pump(app_instance, lambda: not jobs.busy(app_instance))
        status = app_instance.lbl_status.cget("text")
        assert "Steam Restore Failed" in status
        assert "Steam API failed" in status
        assert "See ~/.local/share/vnpm/vnpm.log." in status


def test_gui_settings_tab_toggle_and_save(app_instance, tmp_path):
    # Test toggling between local and smb modes
    app_instance._toggle_settings_fields("smb")
    app_instance.var_mode.set("smb")
    app_instance.entry_local_path.delete(0, "end")
    app_instance.entry_local_path.insert(0, str(tmp_path / "custom_patches"))
    app_instance.smb_entries["smb_server"].delete(0, "end")
    app_instance.smb_entries["smb_server"].insert(0, "192.168.1.200")

    with patch.object(app_instance, "refresh_data"):
        app_instance.save_settings()
        assert app_instance.config_manager.config["mode"] == "smb"
        assert app_instance.config_manager.config["smb_server"] == "192.168.1.200"

    app_instance._toggle_settings_fields("local")
    app_instance.var_mode.set("local")
    with patch.object(app_instance, "refresh_data"):
        app_instance.save_settings()
        assert app_instance.config_manager.config["mode"] == "local"


def test_gui_controller_toolbar_and_button_navigation(app_instance, mock_steam_structure, mock_patch_repo):
    from vnpatchmanager.controller_manager import (
        ACTION_LEFT,
        ACTION_RIGHT,
        ACTION_DOWN,
        ACTION_SELECT,
        ACTION_BACK,
        ACTION_SCROLL_UP,
        ACTION_SCROLL_DOWN
    )

    app_instance.repo.available_patches = {"900001": mock_patch_repo["patch1_manifest"]}
    games = {
        "900001": {
            "name": "Synthetic VN Alpha",
            "path": mock_steam_structure["game1"]["path"],
            "library_path": mock_steam_structure["game1"]["library_path"],
            "is_installed": True
        }
    }
    app_instance.view_var.set("List")
    app_instance._populate_game_list(games)
    app_instance.update()

    app_instance._handle_controller_action(ACTION_SCROLL_UP)
    app_instance._handle_controller_action(ACTION_SCROLL_DOWN)

    app_instance._focused_zone = "CHIPS"
    app_instance._focused_chip_idx = 0
    app_instance._apply_focus_visuals()

    app_instance._handle_controller_action(ACTION_RIGHT)
    assert app_instance._focused_chip_idx == 1
    app_instance._handle_controller_action(ACTION_LEFT)
    assert app_instance._focused_chip_idx == 0

    app_instance._handle_controller_action(ACTION_DOWN)
    assert app_instance._focused_zone == "LIBRARY"
    assert app_instance._focused_card_idx == 0

    with patch.object(app_instance, "run_patch") as mock_p:
        from vnpatchmanager.controller_manager import ACTION_QUICK_ACTION
        app_instance._handle_controller_action(ACTION_QUICK_ACTION)
        # X asks first on the game page; B cancels without applying.
        assert app_instance._focused_zone == "CONFIRM"
        app_instance._handle_controller_action(ACTION_BACK)
        assert app_instance._focused_zone == "DETAIL"
        mock_p.assert_not_called()
    app_instance._handle_controller_action(ACTION_BACK)
    assert app_instance._focused_zone == "LIBRARY"

    app_instance._handle_controller_action(ACTION_SELECT)
    assert app_instance._focused_zone == "DETAIL"
    app_instance._handle_controller_action(ACTION_BACK)
    assert app_instance._focused_zone == "LIBRARY"


def test_gui_controller_grid_multi_card_navigation(app_instance, mock_steam_structure, mock_patch_repo):
    from vnpatchmanager.controller_manager import (
        ACTION_RIGHT,
        ACTION_UP,
        ACTION_DOWN
    )

    app_instance.repo.available_patches = {
        "900001": mock_patch_repo["patch1_manifest"],
        "900002": mock_patch_repo["patch2_manifest"],
        "900003": mock_patch_repo["patch3_manifest"]
    }
    games = {
        "900001": {"name": "Synthetic VN Alpha", "path": mock_steam_structure["game1"]["path"], "library_path": mock_steam_structure["game1"]["library_path"], "is_installed": True},
        "900002": {"name": "Synthetic VN Beta", "path": mock_steam_structure["game2"]["path"], "library_path": mock_steam_structure["game2"]["library_path"], "is_installed": True},
        "900003": {"name": "Synthetic VN Gamma", "path": mock_steam_structure["game1"]["path"], "library_path": mock_steam_structure["game1"]["library_path"], "is_installed": True},
        "900004": {"name": "Synthetic VN Delta", "path": mock_steam_structure["game2"]["path"], "library_path": mock_steam_structure["game2"]["library_path"], "is_installed": True}
    }
    app_instance.view_var.set("Grid")
    app_instance._populate_game_list(games)
    app_instance.update()

    # 1. Start at card 0
    app_instance._focused_zone = "LIBRARY"
    app_instance._focused_card_idx = 0
    app_instance._focused_btn_idx = -1
    app_instance._apply_focus_visuals()

    app_instance.view_var.set("List")
    app_instance._apply_filters_and_render()
    app_instance.update()
    app_instance._focused_zone = "LIBRARY"
    app_instance._focused_card_idx = 0
    app_instance._handle_controller_action(ACTION_RIGHT)
    assert app_instance._focused_card_idx == 1

    app_instance._handle_controller_action(ACTION_DOWN)
    assert app_instance._focused_card_idx == 2

    app_instance._handle_controller_action(ACTION_UP)
    assert app_instance._focused_card_idx == 1

    app_instance._focused_card_idx = 0
    app_instance._handle_controller_action(ACTION_UP)
    assert app_instance._focused_zone == "CHIPS"


def test_gui_refresh_banner_and_search_handlers(app_instance, mock_steam_structure):
    games = {
        "900001": {"name": "Synthetic VN Alpha", "path": mock_steam_structure["game1"]["path"], "library_path": mock_steam_structure["game1"]["library_path"], "is_installed": True}
    }
    app_instance._populate_game_list(games)
    app_instance.update()

    # 1. Test _refresh_banner
    app_instance._refresh_banner("900001")

    # 2. Test search focus and submit handlers
    with patch("vnpatchmanager.steamos_helper.SteamOSHelper.show_onscreen_keyboard") as mock_show:
        app_instance._on_search_focused()
        assert app_instance._focused_zone == "HEADER"
        assert app_instance._focused_header_idx == 0
        mock_show.assert_called_once()

    with patch("vnpatchmanager.steamos_helper.SteamOSHelper.hide_onscreen_keyboard") as mock_hide:
        app_instance._on_search_submit()
        assert app_instance._focused_zone == "LIBRARY"
        mock_hide.assert_called_once()


def test_gui_destroy_and_refresh_error_handling(app_instance):
    # Test destroy stopping controller manager
    listener = app_instance.controller_manager._thread
    assert listener.is_alive()
    app_instance.destroy()
    assert app_instance.controller_manager._running is False
    listener.join(5)
    assert not listener.is_alive()
    # A worker that ends later finds no window, and says nothing about it.
    app_instance.run_on_main_thread(lambda: None)
    app_instance._process_gui_queue()


def test_gui_controller_filter_and_sort_selection(app_instance, mock_steam_structure):
    from vnpatchmanager.controller_manager import (
        ACTION_RIGHT,
        ACTION_SELECT
    )

    games = {
        "900001": {"name": "Synthetic VN Alpha", "path": mock_steam_structure["game1"]["path"], "library_path": mock_steam_structure["game1"]["library_path"], "is_installed": True}
    }
    app_instance._populate_game_list(games)
    app_instance.update()

    app_instance._focused_zone = "CHIPS"
    app_instance._focused_chip_idx = 1
    app_instance._apply_focus_visuals()
    assert app_instance._chip_buttons[1].cget("border_width") == 2
    assert app_instance._chip_buttons[1].cget("border_color") == theme.COLOR_BORDER_FOCUSED

    app_instance._handle_controller_action(ACTION_SELECT)
    assert app_instance.filter_var.get() == "ready"

    app_instance._focused_chip_idx = 2
    app_instance._handle_controller_action(ACTION_SELECT)
    assert app_instance.filter_var.get() == "patched"

    app_instance._focused_zone = "CHIPS"
    app_instance._focused_chip_idx = 5
    assert app_instance.sort_var.get() == "A-Z"
    app_instance._handle_controller_action(ACTION_SELECT)
    assert app_instance.sort_var.get() == "Z-A"

    app_instance._handle_controller_action(ACTION_RIGHT)
    assert app_instance._focused_chip_idx == 6
    assert app_instance._view_frame.cget("border_width") == 2
    assert app_instance.view_var.get() == "Posters"
    app_instance._handle_controller_action(ACTION_SELECT)
    assert app_instance.view_var.get() == "List"


def test_gui_controller_tab_bar_spatial_navigation(app_instance, mock_steam_structure):
    from vnpatchmanager.controller_manager import (
        ACTION_LEFT,
        ACTION_RIGHT,
        ACTION_UP,
        ACTION_BACK,
        ACTION_SELECT,
    )

    games = {
        "900001": {"name": "Synthetic VN Alpha", "path": mock_steam_structure["game1"]["path"], "library_path": mock_steam_structure["game1"]["library_path"], "is_installed": True}
    }
    app_instance._populate_game_list(games)
    app_instance.update()

    app_instance._focused_zone = "CHIPS"
    app_instance._focused_chip_idx = 0
    app_instance._handle_controller_action(ACTION_UP)
    assert app_instance._focused_zone == "HEADER"
    assert app_instance._focused_header_idx == 1
    assert app_instance.btn_refresh.cget("border_color") == theme.COLOR_BORDER_FOCUSED

    app_instance._handle_controller_action(ACTION_RIGHT)
    app_instance._handle_controller_action(ACTION_RIGHT)
    assert app_instance._focused_header_idx == 3
    app_instance._handle_controller_action(ACTION_SELECT)
    assert app_instance._settings_open is True
    assert app_instance._focused_zone == "SETTINGS"

    from vnpatchmanager.gui import MODE_SMB_DISPLAY, MODE_LOCAL_DISPLAY
    app_instance._handle_controller_action(ACTION_RIGHT)
    assert app_instance.var_mode.get() == "smb"
    assert app_instance._chip_network.cget("text") == MODE_SMB_DISPLAY
    app_instance._handle_controller_action(ACTION_LEFT)
    assert app_instance.var_mode.get() == "local"
    assert app_instance._chip_local.cget("text") == MODE_LOCAL_DISPLAY

    app_instance._handle_controller_action(ACTION_BACK)
    assert app_instance._settings_open is False
    assert app_instance._focused_zone == "LIBRARY"


def test_gui_controller_header_scan_button_navigation(app_instance):
    from unittest.mock import patch
    from vnpatchmanager.controller_manager import (
        ACTION_LEFT,
        ACTION_UP,
        ACTION_DOWN,
        ACTION_SELECT
    )

    app_instance._focused_zone = "CHIPS"
    app_instance._focused_chip_idx = 0
    app_instance._handle_controller_action(ACTION_UP)
    assert app_instance._focused_zone == "HEADER"
    assert app_instance._focused_header_idx == 1
    assert app_instance.btn_refresh.cget("border_width") == 2
    assert app_instance.btn_refresh.cget("border_color") == theme.COLOR_BORDER_FOCUSED

    with patch.object(app_instance, "refresh_data") as mock_refresh:
        app_instance._handle_controller_action(ACTION_SELECT)
        mock_refresh.assert_called_once()

    app_instance._handle_controller_action(ACTION_LEFT)
    assert app_instance._focused_header_idx == 0
    assert app_instance._search_frame.cget("border_width") == 2

    app_instance._handle_controller_action(ACTION_DOWN)
    assert app_instance._focused_zone == "CHIPS"


def test_placeholder_steam_app_name_resolution(app_instance):
    """Verifies that uninstalled or local patch games with 'Steam App #xxxx' names resolve to canonical titles."""
    synthetic_game = {
        "name": "Steam App #990001",
        "path": "",
        "library_path": "",
        "is_installed": False,
        "vndb": {
            "vn_id": "v99999",
            "vn_title": "Synthetic Mystery Novel",
            "is_vn": True,
            "has_18plus_en_patch": True,
            "rating": 8.5
        }
    }

    # Verify status info resolution
    status_info = app_instance._compute_status_info("990001", synthetic_game)
    assert synthetic_game["name"] == "Synthetic Mystery Novel"
    assert "synthetic mystery novel" in status_info["search_haystack"]

    # Test patch repository game_name fallback when vndb title is missing
    synthetic_patch_game = {
        "name": "Steam App #990002",
        "path": "",
        "library_path": "",
        "is_installed": False,
        "vndb": {}
    }
    app_instance.repo.available_patches["990002"] = {
        "steam_app_id": "990002",
        "game_name": "Synthetic Fantasy Chronicle"
    }
    status_info_2 = app_instance._compute_status_info("990002", synthetic_patch_game)
    assert synthetic_patch_game["name"] == "Synthetic Fantasy Chronicle"
    assert "synthetic fantasy chronicle" in status_info_2["search_haystack"]


def test_is_entry_widget(app_instance):
    assert app_instance._is_entry_widget(app_instance.entry_search) is True
    assert app_instance._is_entry_widget(app_instance.entry_local_path) is True
    if hasattr(app_instance.entry_search, "_entry"):
        assert app_instance._is_entry_widget(app_instance.entry_search._entry) is True
    assert app_instance._is_entry_widget(app_instance.btn_refresh) is False
    assert app_instance._is_entry_widget(app_instance.lbl_status) is False
    assert app_instance._is_entry_widget(None) is False


def test_on_key_event_filtering(app_instance):
    from unittest.mock import MagicMock
    from vnpatchmanager.controller_manager import ACTION_SELECT, ACTION_BACK, ACTION_UP

    # 1. When focus is NOT on entry widget
    with patch.object(app_instance, "focus_get", return_value=app_instance):
        with patch.object(app_instance, "_handle_controller_action") as mock_action:
            event = MagicMock(keysym="Up")
            res = app_instance._on_key_event(ACTION_UP, event)
            assert res == "break"
            mock_action.assert_called_with(ACTION_UP)

    # 2. When focus IS on entry widget
    with patch.object(app_instance, "focus_get", return_value=app_instance.entry_search):
        for sym in ["space", "BackSpace", "w", "a", "s", "d"]:
            event = MagicMock(keysym=sym)
            assert app_instance._on_key_event(ACTION_SELECT, event) is None

        # Escape in entry -> triggers ACTION_BACK and returns "break"
        with patch.object(app_instance, "_handle_controller_action") as mock_action, \
             patch.object(app_instance, "focus_set"):
            event = MagicMock(keysym="Escape")
            assert app_instance._on_key_event(ACTION_BACK, event) == "break"
            mock_action.assert_called_with(ACTION_BACK)

        # Up/Down in entry -> triggers navigation and returns "break"
        with patch.object(app_instance, "_handle_controller_action") as mock_action, \
             patch.object(app_instance, "focus_set"):
            event = MagicMock(keysym="Up")
            assert app_instance._on_key_event(ACTION_UP, event) == "break"
            mock_action.assert_called_with(ACTION_UP)


def test_ensure_game_mode_focus(app_instance):
    with patch.object(app_instance, "focus_force") as mock_focus:
        app_instance._ensure_game_mode_focus()
        mock_focus.assert_called_once()


def test_sample_vn_uninstalled_name_resolution(app_instance):
    synthetic_game = {
        "name": "Steam App #900003",
        "path": "",
        "library_path": "",
        "is_installed": False,
        "vndb": {
            "vn_id": "v90003",
            "vn_title": "Sample VN Original",
            "steam_title": "Sample VN Part III",
            "is_vn": True,
            "has_18plus_en_patch": True,
            "rating": 7.4,
        },
    }

    # Verify status info resolves to steam_title over vn_title
    status_info = app_instance._compute_status_info("900003", synthetic_game)
    assert synthetic_game["name"] == "Sample VN Part III"
    assert "sample vn part iii" in status_info["search_haystack"]
    # vn_title should still be present in the search haystack for easy searchability
    assert "sample vn original" in status_info["search_haystack"]








