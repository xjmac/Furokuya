"""Settings stays a page of this window, and closing it does not end the process."""

from PySide6.QtGui import QGuiApplication

from furokuya.qt.links import open_link
from furokuya.steamos_helper import SteamOSHelper

from tests.qt.helpers import find, seek, wait_until


def test_settings_opens_over_the_header_and_done_returns(empty):
    assert find(empty, "btnSettings").isVisible()
    empty.host.openSettings()
    wait_until(lambda: find(empty, "settingsPage").isVisible())
    assert find(empty, "btnSettings").isVisible() is False
    assert find(empty, "strip done").property("text") == "Done"
    empty.host.handleAction("BACK")
    wait_until(lambda: empty.host.pages.settingsOpen is False)
    assert find(empty, "btnSettings").isVisible()


def test_destroy_does_not_end_the_process(empty):
    empty.host.destroy()
    assert empty.host.closed is True
    assert QGuiApplication.instance() is not None
    empty.host.destroy()
    empty.host.run_on_main_thread(lambda: None)


def test_a_link_in_game_mode_is_a_dialog_with_a_qr_code(empty, monkeypatch):
    asked = []
    monkeypatch.setattr(SteamOSHelper, "is_game_mode", staticmethod(lambda: True))
    monkeypatch.setattr(SteamOSHelper, "open_url_in_steam", staticmethod(lambda url: asked.append(url) or True))
    assert open_link(empty.host, "https://example.test/sample") is True
    assert asked == ["https://example.test/sample"]
    wait_until(lambda: seek(empty, "dialogTitle") is not None)
    assert find(empty, "dialogTitle").property("text") == "Open this link"
    assert find(empty, "dialogBody").property("text") == "https://example.test/sample"
    assert find(empty, "qrCode").property("source").toString().startswith("image://picture/")
    empty.host.handleAction("BACK")
    wait_until(lambda: empty.host.dialogs.top() is None)


def test_a_desktop_without_a_browser_shows_the_same_dialog(empty, monkeypatch):
    monkeypatch.setattr(SteamOSHelper, "is_game_mode", staticmethod(lambda: False))
    monkeypatch.setattr("furokuya.qt.links.webbrowser.open", lambda _url: False)
    assert open_link(empty.host, "https://example.test/sample") is False
    wait_until(lambda: seek(empty, "dialogTitle") is not None)
    assert find(empty, "dialogBody").property("text") == "https://example.test/sample"


def test_a_dialog_button_is_tall_enough_to_touch(empty):
    from furokuya.qt import dialogs

    dialogs.notify(empty.host, "Saved", "Sample VN is ready.")
    wait_until(lambda: seek(empty, "dialogButton0") is not None)
    button = find(empty, "dialogButton0")
    assert button.height() >= 44
    assert empty.host.dialogs.top().button_height in (50, 56)
