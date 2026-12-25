"""Text entry and links with only a pad (Game Mode).

Covers: the on-screen keyboard opens when a Settings or Add-modal field is
activated (and not while passing it), the Add modal's path field is in the pad
focus order, the keyboard helper debounces and only closes a keyboard it
opened, Steam Deck detection by distribution id, links in Game Mode (Steam's
overlay browser plus the address and a QR code), and B in Settings with
unsaved edits (Save / Discard / Keep editing).

Seams stubbed: subprocess.Popen and shutil.which (Steam / xdg-open), the
browser (webbrowser.open), window focus and the Steam scanner.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from vnpatchmanager import VNPatchManagerApp, qr
from vnpatchmanager.controller_manager import (
    ACTION_BACK,
    ACTION_DOWN,
    ACTION_LEFT,
    ACTION_RIGHT,
    ACTION_SELECT,
    ACTION_UP,  # noqa: F401
)
from vnpatchmanager.gui import dialogs, links
from vnpatchmanager.gui.modals.non_steam_modal import show_add_non_steam_modal
from vnpatchmanager.steamos_helper import SteamOSHelper

URL = "https://www.steamgriddb.com/profile/preferences/api"


@pytest.fixture(autouse=True)
def _fresh_osk_state():
    SteamOSHelper._osk_requested = False
    SteamOSHelper._osk_last_call = 0.0
    yield
    SteamOSHelper._osk_requested = False
    SteamOSHelper._osk_last_call = 0.0


@pytest.fixture
def app(temp_config_dir):
    with patch.object(VNPatchManagerApp, "refresh_data"):
        instance = VNPatchManagerApp()
    instance.withdraw()
    instance._app_has_focus = lambda: True
    instance._app_focused = True
    yield instance
    for dialog in dialogs.open_dialogs(instance):
        dialog.close()
    try:
        instance.destroy()
    except Exception:
        pass


def _texts(widget):
    found = []
    for child in widget.winfo_children():
        try:
            found.append(child.cget("text"))
        except Exception:
            pass
        found.extend(_texts(child))
    return found


def _only_dialog(app):
    open_now = dialogs.open_dialogs(app)
    assert len(open_now) == 1, [d.title for d in open_now]
    return open_now[0]


# ------------------------------------------------------------ keyboard helper


def test_deck_detection_uses_the_distribution_id(monkeypatch, tmp_path):
    monkeypatch.delenv("STEAM_DECK", raising=False)
    monkeypatch.delenv("SteamDeck", raising=False)
    missing = str(tmp_path / "no-dmi")
    other = tmp_path / "os-release-other"
    other.write_text('NAME="Other Linux"\nID=other\nHOME_URL="https://example.com/steamos-fork"\n'
                     'PRETTY_NAME="Other, not SteamOS"\n')
    assert SteamOSHelper.is_steam_deck(os_release_path=str(other), dmi_product_path=missing) is False

    deck = tmp_path / "os-release-deck"
    deck.write_text('NAME="SteamOS"\nID=steamos\n')
    assert SteamOSHelper.is_steam_deck(os_release_path=str(deck), dmi_product_path=missing) is True

    variant = tmp_path / "os-release-variant"
    variant.write_text('ID=arch\nVARIANT_ID=steamdeck\n')
    assert SteamOSHelper.is_steam_deck(os_release_path=str(variant), dmi_product_path=missing) is True


def test_keyboard_requests_are_debounced():
    with patch.object(SteamOSHelper, "is_steam_deck", return_value=True), \
         patch("shutil.which", return_value="/usr/bin/steam"), \
         patch("subprocess.Popen") as popen:
        assert SteamOSHelper.show_onscreen_keyboard() is True
        assert SteamOSHelper.show_onscreen_keyboard() is False
        assert SteamOSHelper.show_onscreen_keyboard() is False
        assert popen.call_count == 1
        SteamOSHelper._osk_last_call -= SteamOSHelper.OSK_DEBOUNCE_S + 0.1
        assert SteamOSHelper.show_onscreen_keyboard() is True
        assert popen.call_count == 2


def test_hide_does_nothing_unless_vnpm_opened_the_keyboard():
    with patch("shutil.which", return_value="/usr/bin/steam"), patch("subprocess.Popen") as popen:
        assert SteamOSHelper.hide_onscreen_keyboard() is False
        popen.assert_not_called()
    # Off a Deck nothing is opened, so nothing is closed either.
    with patch.object(SteamOSHelper, "is_steam_deck", return_value=False), \
         patch.object(SteamOSHelper, "is_game_mode", return_value=False), \
         patch("shutil.which", return_value="/usr/bin/steam"), patch("subprocess.Popen") as popen:
        SteamOSHelper.show_onscreen_keyboard()
        assert SteamOSHelper.hide_onscreen_keyboard() is False
        popen.assert_not_called()


def test_hide_closes_once_after_an_open():
    with patch.object(SteamOSHelper, "is_steam_deck", return_value=True), \
         patch("shutil.which", return_value="/usr/bin/steam"), patch("subprocess.Popen") as popen:
        SteamOSHelper.show_onscreen_keyboard()
        assert SteamOSHelper.hide_onscreen_keyboard() is True
        assert SteamOSHelper.hide_onscreen_keyboard() is False
        assert popen.call_count == 2


def test_open_url_in_steam_only_passes_web_addresses():
    with patch("shutil.which", side_effect=lambda c: "/usr/bin/steam" if c == "steam" else None), \
         patch("subprocess.Popen") as popen:
        assert SteamOSHelper.open_url_in_steam(URL) is True
        assert popen.call_args[0][0] == ["steam", f"steam://openurl/{URL}"]
        popen.reset_mock()
        assert SteamOSHelper.open_url_in_steam("file:///etc/passwd") is False
        assert SteamOSHelper.open_url_in_steam("steam://run/1") is False
        assert SteamOSHelper.open_url_in_steam("") is False
        popen.assert_not_called()


# ------------------------------------------------------------------ QR encoder


def _read_format(matrix):
    size = len(matrix)
    bits = 0
    for i in range(8):
        bits |= int(matrix[8][size - 1 - i]) << i
    for i in range(8, 15):
        bits |= int(matrix[size - 15 + i][8]) << i
    return bits


def test_qr_has_finder_patterns_timing_and_valid_format_bits():
    matrix = qr.encode(URL)
    size = len(matrix)
    assert size == len(matrix[0]) and (size - 17) % 4 == 0
    for ox, oy in ((0, 0), (size - 7, 0), (0, size - 7)):
        for dy in range(7):
            for dx in range(7):
                ring = max(abs(dx - 3), abs(dy - 3))
                assert matrix[oy + dy][ox + dx] == (ring != 2)
    assert all(matrix[6][i] == (i % 2 == 0) for i in range(8, size - 8))
    assert all(matrix[i][6] == (i % 2 == 0) for i in range(8, size - 8))
    # Format information: BCH(15,5) codeword (mask applied) for level L.
    bits = _read_format(matrix) ^ 0x5412
    assert bits >> 10 == (1 << 3 | 0)
    rem = bits >> 10
    for _ in range(10):
        rem = (rem << 1) ^ ((rem >> 9) * 0x537)
    assert rem == bits & 0x3FF


def test_qr_data_codewords_round_trip_for_a_single_block_symbol():
    text = "https://example.com/a"
    matrix = qr.encode(text)
    version = (len(matrix) - 17) // 4
    assert version <= 5, "a short link fits one block"
    # Rebuild the function-pattern mask the same way the encoder does, then read the data back.
    builder = qr._Matrix(version)
    builder.draw_function_patterns()
    size = builder.size
    bits = []
    right = size - 1
    while right >= 1:
        if right == 6:
            right = 5
        for vert in range(size):
            for j in range(2):
                x = right - j
                y = size - 1 - vert if ((right + 1) & 2) == 0 else vert
                if not builder.function[y][x]:
                    bits.append(matrix[y][x] ^ ((x + y) % 2 == 0))
        right -= 2
    words = [int("".join("1" if b else "0" for b in bits[i:i + 8]), 2) for i in range(0, len(bits) - 7, 8)]
    data = text.encode()
    assert words[0] >> 4 == 0b0100
    length = ((words[0] & 0xF) << 4) | (words[1] >> 4)
    assert length == len(data)
    decoded = bytes((((words[1 + i] & 0xF) << 4) | (words[2 + i] >> 4)) for i in range(length))
    assert decoded == data
    # Error correction words follow the data: re-derive and compare.
    capacity = qr._data_codewords(version)
    ecc = qr._rs_remainder(words[:capacity], qr._rs_divisor(qr._ECC_PER_BLOCK[version - 1]))
    assert words[capacity:capacity + len(ecc)] == ecc


def test_qr_multi_block_version_and_too_long_text():
    long_text = "https://example.com/" + "a" * 120
    matrix = qr.encode(long_text)
    assert (len(matrix) - 17) // 4 >= 6
    with pytest.raises(ValueError):
        qr.encode("x" * 400)


def test_qr_known_reed_solomon_vector():
    # Widely published version 1-M example (16 data words, 10 check words); also
    # appending the remainder to the data leaves a zero remainder.
    divisor = qr._rs_divisor(10)
    data = [32, 91, 11, 120, 209, 114, 220, 77, 67, 64, 236, 17, 236, 17, 236, 17]
    ecc = qr._rs_remainder(data, divisor)
    assert qr._rs_remainder(data + ecc, divisor) == [0] * 10
    assert ecc == [196, 35, 39, 119, 235, 215, 231, 226, 93, 23]


# ------------------------------------------------------------------- links


def test_game_mode_link_uses_steam_and_shows_address_and_qr(app):
    with patch.object(SteamOSHelper, "is_game_mode", return_value=True), \
         patch.object(SteamOSHelper, "open_url_in_steam", return_value=True) as steam, \
         patch("vnpatchmanager.gui.links.webbrowser.open") as browser:
        assert links.open_link(app, URL) is True
    steam.assert_called_once_with(URL)
    browser.assert_not_called()
    dialog = _only_dialog(app)
    assert URL in _texts(dialog.card)
    assert getattr(dialog, "qr_label", None) is not None
    # A closes it.
    app._handle_pad_action(ACTION_SELECT)
    assert dialogs.open_dialogs(app) == []


def test_game_mode_link_still_shows_the_address_when_steam_cannot_open_it(app):
    with patch.object(SteamOSHelper, "is_game_mode", return_value=True), \
         patch.object(SteamOSHelper, "open_url_in_steam", return_value=False):
        assert links.open_link(app, URL) is False
    assert _only_dialog(app).title == "Open this link"


def test_desktop_link_uses_the_browser_only(app):
    with patch.object(SteamOSHelper, "is_game_mode", return_value=False), \
         patch.object(SteamOSHelper, "open_url_in_steam") as steam, \
         patch("vnpatchmanager.gui.links.webbrowser.open", return_value=True) as browser:
        assert links.open_link(app, URL) is True
    browser.assert_called_once_with(URL)
    steam.assert_not_called()
    assert dialogs.open_dialogs(app) == []


def test_settings_get_key_button_opens_the_link_through_the_helper(app):
    with patch("vnpatchmanager.gui.settings_tab.open_link") as opener:
        app._btn_get_key.invoke()
        app._btn_luna_project.invoke()
    assert opener.call_args_list[0][0] == (app, "https://www.steamgriddb.com/profile/preferences/api")
    assert opener.call_args_list[1][0][1].startswith("https://github.com/")


def test_qr_image_is_black_and_white_with_a_quiet_zone():
    image = links.qr_image(URL)
    assert image is not None
    assert image.getpixel((0, 0)) == 255
    assert {value for _count, value in image.getcolors()} <= {0, 255}
    assert links.qr_image("x" * 400) is None


# -------------------------------------------------- keyboard on field activation


def test_a_on_a_settings_field_opens_the_keyboard(app):
    app._open_settings()
    targets = app._settings_targets()
    app._settings_index = targets.index(app.entry_local_path)
    with patch.object(SteamOSHelper, "show_onscreen_keyboard") as show:
        app._handle_pad_action(ACTION_SELECT)
    show.assert_called_once_with()


def test_a_on_a_settings_button_does_not_open_the_keyboard(app):
    app._open_settings()
    targets = app._settings_targets()
    app._settings_index = targets.index(app._chip_network)
    with patch.object(SteamOSHelper, "show_onscreen_keyboard") as show:
        app._handle_pad_action(ACTION_SELECT)
    show.assert_not_called()


def test_every_settings_text_field_opens_the_keyboard(app):
    app._open_settings()
    app._set_connection("smb")
    fields = [app.smb_entries[k] for k in app.smb_entries] + [app.entry_sgdb_key]
    for entry in fields:
        app._settings_index = app._settings_targets().index(entry)
        with patch.object(SteamOSHelper, "show_onscreen_keyboard") as show:
            app._activate_settings()
        show.assert_called_once_with()


def test_moving_off_a_settings_field_closes_the_keyboard(app):
    app._open_settings()
    app._settings_index = app._settings_targets().index(app.entry_local_path)
    with patch.object(SteamOSHelper, "hide_onscreen_keyboard") as hide:
        app._handle_pad_action(ACTION_DOWN)
    hide.assert_called()


# ------------------------------------------------------------- Add modal focus


@pytest.fixture
def modal(app):
    app.non_steam_manager = MagicMock()
    app.non_steam_manager.match_vn_metadata.return_value = {"title": "Sample VN", "vndb_id": None}
    app.steam_scanner = SimpleNamespace(get_steam_root=lambda: None)
    created = show_add_non_steam_modal(app)
    yield created
    try:
        if created.winfo_exists():
            created._close_add_modal()
    except Exception:
        pass


def test_add_modal_path_field_is_in_the_pad_focus_order(modal):
    handler = modal._controller_handler
    names = modal._focus_names
    assert names["path"] < names["browse"] < names["title"] < names["create"] < names["cancel"]
    order = []
    modal._focus_state["index"] = names["path"]
    for _ in range(len(names) - 1):
        order.append(modal._focus_state["index"])
        handler(ACTION_DOWN)
    order.append(modal._focus_state["index"])
    assert order == sorted(names.values()), "Down visits the path field, then every other item"
    handler(ACTION_UP)
    assert modal._focus_state["index"] == names["create"]


def test_add_modal_side_moves_between_path_and_browse_and_the_buttons(modal):
    handler = modal._controller_handler
    names = modal._focus_names
    modal._focus_state["index"] = names["path"]
    handler(ACTION_RIGHT)
    assert modal._focus_state["index"] == names["browse"]
    handler(ACTION_LEFT)
    assert modal._focus_state["index"] == names["path"]
    modal._focus_state["index"] = names["create"]
    handler(ACTION_RIGHT)
    assert modal._focus_state["index"] == names["cancel"]
    handler(ACTION_LEFT)
    assert modal._focus_state["index"] == names["create"]


def test_add_modal_a_on_the_path_field_types_into_it_with_the_keyboard(modal):
    handler = modal._controller_handler
    handler(ACTION_LEFT)  # from Browse to the path field
    assert modal._focus_state["index"] == modal._focus_names["path"]
    with patch.object(SteamOSHelper, "show_onscreen_keyboard") as show:
        handler(ACTION_SELECT)
    show.assert_called_once_with()
    assert modal._path_frame.cget("border_width") == 2


def test_add_modal_moving_through_fields_does_not_open_the_keyboard(modal):
    handler = modal._controller_handler
    names = modal._focus_names
    modal._focus_state["index"] = names["path"]
    with patch.object(SteamOSHelper, "show_onscreen_keyboard") as show:
        handler(ACTION_DOWN)
        handler(ACTION_DOWN)
        handler(ACTION_DOWN)
    show.assert_not_called()


def test_add_modal_browse_is_still_the_first_focus(modal):
    assert modal._focus_state["index"] == modal._focus_names["browse"]


# ---------------------------------------------- B in Settings with unsaved edits


def test_b_in_clean_settings_closes_without_asking(app):
    app._open_settings()
    app._handle_pad_action(ACTION_BACK)
    assert app._settings_open is False
    assert dialogs.open_dialogs(app) == []


def test_b_with_unsaved_edits_asks_save_discard_or_keep(app, tmp_path):
    app._open_settings()
    app.entry_sgdb_key.insert(0, "abc")
    app._handle_pad_action(ACTION_BACK)
    dialog = _only_dialog(app)
    assert app._settings_open is True
    assert dialog.button_texts() == ["Save", "Discard", "Keep editing"]
    # B answers Keep editing: still in Settings, text kept.
    app._handle_pad_action(ACTION_BACK)
    assert dialogs.open_dialogs(app) == []
    assert app._settings_open is True
    assert app.entry_sgdb_key.get() == "abc"


def test_unsaved_edits_prompt_default_is_keep_editing(app):
    app._open_settings()
    app.entry_sgdb_key.insert(0, "abc")
    app._handle_pad_action(ACTION_BACK)
    dialog = _only_dialog(app)
    assert dialog.focus_index == 2
    app._handle_pad_action(ACTION_SELECT)
    assert app._settings_open is True


def test_discard_restores_the_fields_and_closes(app):
    app._open_settings()
    stored = app.config_manager.config.get("steamgriddb_api_key", "")
    app.entry_sgdb_key.insert(0, "abc")
    app.switch_sgdb_nsfw.toggle()
    app._set_connection("smb")
    app.smb_entries["smb_server"].insert(0, "nas")
    app._handle_pad_action(ACTION_BACK)
    _only_dialog(app).press("Discard")
    assert app._settings_open is False
    assert app.entry_sgdb_key.get() == stored
    assert app.smb_entries["smb_server"].get() == ""
    assert app.var_mode.get() == "local"
    assert bool(app.switch_sgdb_nsfw.get()) is bool(app.config_manager.config.get("steamgriddb_nsfw", True))
    assert app._settings_has_unsaved_edits() is False
    assert app.config_manager.config.get("steamgriddb_api_key", "") == stored


def test_save_stores_the_edits_and_closes(app):
    app._open_settings()
    app.entry_sgdb_key.insert(0, "abc")
    app._handle_pad_action(ACTION_BACK)
    with patch.object(app, "refresh_data"):
        _only_dialog(app).press("Save")
    assert app._settings_open is False
    assert app.config_manager.config["steamgriddb_api_key"] == "abc"
    assert app._settings_has_unsaved_edits() is False


def test_back_button_asks_too_and_a_second_press_does_not_stack_prompts(app):
    app._open_settings()
    app.entry_local_path.insert(0, "/home/user/Patches")
    app._request_close_settings()
    app._request_close_settings()
    assert len(dialogs.open_dialogs(app)) == 1
    assert app._settings_open is True


def test_edit_back_to_the_stored_value_is_not_unsaved(app):
    app._open_settings()
    app.entry_sgdb_key.insert(0, "abc")
    assert app._settings_has_unsaved_edits() is True
    app.entry_sgdb_key.delete(0, "end")
    assert app._settings_has_unsaved_edits() is False
    app._handle_pad_action(ACTION_BACK)
    assert app._settings_open is False


# -------------------------------------------------- a tap opens the keyboard


def _tap(app, entry):
    entry._entry.event_generate("<Button-1>")
    app.update()


def test_a_tap_in_a_settings_field_opens_the_keyboard(app):
    app._open_settings()
    app._set_connection("smb")
    app.update()
    for entry in (*app.smb_entries.values(), app.entry_sgdb_key, app.entry_local_path):
        with patch.object(SteamOSHelper, "show_onscreen_keyboard") as show:
            entry.focus_set()  # the focus alone does not
            app.update()
            show.assert_not_called()
            _tap(app, entry)
            _tap(app, entry)  # it may have been closed since
            assert show.call_args_list == [(), ()]


def test_the_pad_passes_the_settings_fields_without_the_keyboard(app):
    app._open_settings()
    app._set_connection("smb")
    with patch.object(SteamOSHelper, "show_onscreen_keyboard") as show:
        for _target in app._settings_targets():
            app._handle_pad_action(ACTION_DOWN)
            app.update()
    show.assert_not_called()


def test_a_tap_in_the_add_window_opens_the_keyboard_and_takes_the_focus_along(app, modal):
    for entry, name in ((modal._entry_title, "title"), (modal._entry_path, "path")):
        with patch.object(SteamOSHelper, "show_onscreen_keyboard") as show:
            _tap(app, entry)
        show.assert_called_once_with()
        assert modal._focus_state["index"] == modal._focus_names[name]
        assert app.focus_get() in (None, entry._entry)


def test_a_tap_outside_a_deck_opens_nothing(app):
    app._open_settings()
    with patch.object(SteamOSHelper, "is_steam_deck", return_value=False), \
         patch.object(SteamOSHelper, "is_game_mode", return_value=False), patch("subprocess.Popen") as popen:
        _tap(app, app.entry_local_path)
    popen.assert_not_called()


# -------------------------------------------------- links that cannot be opened


@pytest.mark.parametrize("browser", [{"return_value": False}, {"side_effect": OSError("no browser")}], ids=["none", "error"])
def test_a_desktop_without_a_browser_shows_the_address(app, browser):
    with patch.object(SteamOSHelper, "is_game_mode", return_value=False), \
         patch("vnpatchmanager.gui.links.webbrowser.open", **browser):
        assert links.open_link(app, URL) is False
    dialog = _only_dialog(app)
    assert URL in _texts(dialog.card) and dialog.qr_label is not None


@pytest.mark.parametrize("vn_info, shown", [
    ({}, False), ({"vn_id": "v900001"}, True), ({"vndb_url": "https://vndb.org/v900001"}, True),
])
def test_the_game_page_links_to_vndb_only_with_an_address(app, vn_info, shown):
    status = {"has_vndb_18_patch": True, "is_installed": True, "vn_info": vn_info}
    page = app._open_game_page("900001", {"name": "Sample VN"}, status)
    texts = [button.cget("text") for button in page._action_buttons]
    assert ("Open on VNDB" in texts) is shown and ("Get the patch" in texts) is shown
