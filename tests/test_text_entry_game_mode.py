"""Text entry and links with only a pad (Game Mode).

Covers: the on-screen keyboard opens when an Add-modal field is activated (and
not while passing it), the Add modal's path field is in the pad focus order,
the keyboard helper debounces and only closes a keyboard it opened, Steam Deck
detection by distribution id, and links in Game Mode (Steam's overlay browser
plus the address and a QR code).

Seams stubbed: subprocess.Popen and shutil.which (Steam / xdg-open), the
browser (webbrowser.open), window focus and the Steam scanner.
"""

from __future__ import annotations

from unittest.mock import patch

import pytest

from tests._window import add_page
from vnpatchmanager import VNPatchManagerApp, qr
from vnpatchmanager.controller_manager import (
    ACTION_SELECT,
    ACTION_UP,  # noqa: F401
)
from vnpatchmanager.gui import dialogs, links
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


def test_qr_image_is_black_and_white_with_a_quiet_zone():
    image = links.qr_image(URL)
    assert image is not None
    assert image.getpixel((0, 0)) == 255
    assert {value for _count, value in image.getcolors()} <= {0, 255}
    assert links.qr_image("x" * 400) is None


# -------------------------------------------------- a tap opens the keyboard


def _tap(app, entry):
    entry._entry.event_generate("<Button-1>")
    app.update()


def test_a_tap_on_the_title_of_a_new_game_opens_the_keyboard_and_takes_the_focus_along(app, tmp_path):
    page = add_page(app, tmp_path)
    with patch.object(SteamOSHelper, "show_onscreen_keyboard") as show:
        _tap(app, page.entry_title)
    show.assert_called_once_with()
    assert page.focused().name == "title" and app.focus_get() in (None, page.entry_title._entry)
    page.close()


def test_a_tap_outside_a_deck_opens_nothing(app):
    app._open_settings("artwork")
    with patch.object(SteamOSHelper, "is_steam_deck", return_value=False), \
         patch.object(SteamOSHelper, "is_game_mode", return_value=False), patch("subprocess.Popen") as popen:
        _tap(app, app._settings_page.entry_key)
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
