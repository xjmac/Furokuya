"""Links: the browser on a desktop, and the address with its code where there is none."""

import pytest

from furokuya.qt import links
from furokuya.steamos_helper import SteamOSHelper

ADDRESS = "https://vndb.org/v900001"


@pytest.fixture
def host(empty, monkeypatch):
    monkeypatch.setattr(SteamOSHelper, "is_game_mode", lambda *_a: False)
    return empty.host


def test_a_browser_that_opens_needs_no_dialog(host, monkeypatch):
    opened = []
    monkeypatch.setattr(links.webbrowser, "open", lambda url: opened.append(url) or True)
    assert links.open_link(host, ADDRESS) is True
    assert opened == [ADDRESS] and host.dialogs.top() is None


@pytest.mark.parametrize("error", [False, True])
def test_without_a_browser_the_address_is_shown(host, monkeypatch, error):
    def browser(_url):
        if error:
            raise OSError("no browser")
        return False

    monkeypatch.setattr(links.webbrowser, "open", browser)
    assert links.open_link(host, ADDRESS) is False
    dialog = host.dialogs.top()
    assert dialog.title == "Open this link" and dialog.body == ADDRESS and dialog.qr_source.startswith("image://picture/")


def test_in_game_mode_steam_opens_it_and_the_address_is_shown(host, monkeypatch):
    monkeypatch.setattr(SteamOSHelper, "is_game_mode", lambda *_a: True)
    monkeypatch.setattr(SteamOSHelper, "open_url_in_steam", lambda _url: True)
    assert links.open_link(host, ADDRESS) is True
    assert host.dialogs.top().body == ADDRESS


def test_an_address_that_is_too_long_for_a_code_is_still_shown(host):
    dialog = links.show_link_dialog(host, ADDRESS + "?" + "a" * 5000)
    assert links.qr_image(dialog.body) is None and not dialog.qr_source
