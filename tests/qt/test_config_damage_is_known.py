"""A damaged settings file is said in the window, and Dismiss forgets it."""

from furokuya.config_manager import ConfigManager
from furokuya.qt.app import build as real_build

from tests.qt.helpers import click, close, find, opened, resize, wait_until


def test_the_window_says_the_file_was_damaged_and_dismiss_forgets_it(monkeypatch):
    def wrapped():
        services = real_build()
        services.config_manager.load_warning = "A backup from yesterday was loaded."
        return services

    monkeypatch.setattr("furokuya.qt.app.build", wrapped)
    window = opened()
    try:
        wait_until(lambda: window.host.configShown)
        strip = find(window, "noticeConfig")
        assert strip.property("visible") is True
        assert strip.property("lead") == "Settings file was damaged."
        assert strip.property("rest") == "A backup from yesterday was loaded."
        click(find(window, "configDismiss"))
        wait_until(lambda: window.host.configShown is False)
        assert window.host.config_manager.load_warning is None
        assert find(window, "noticeConfig").property("visible") is False
    finally:
        close(window)


def damaged(isolation):
    settings = isolation.config_file
    settings.parent.mkdir(parents=True, exist_ok=True)
    settings.write_text('{"mode": "loc', encoding="utf-8")
    return settings


def test_damaged_settings_are_kept_aside_and_written_only_when_the_user_changes_one(furokuya_isolation):
    settings = damaged(furokuya_isolation)
    window = opened()
    try:
        host = window.host
        wait_until(lambda: host.configShown)
        aside = list(settings.parent.glob("config.json.corrupt-*"))
        assert len(aside) == 1 and aside[0].name in find(window, "noticeConfig").property("rest")
        assert host.config_manager.update_and_save({"steam_art": True}) is False and not settings.exists()  # Furokuya itself
        assert host._save_settings({"steamgriddb_nsfw": True}) is True  # a switch in Settings
        assert ConfigManager().config["steamgriddb_nsfw"] is True
    finally:
        close(window)


def test_settings_that_cannot_be_read_are_not_taken_for_none(furokuya_isolation):
    """The file is there, but reading it fails."""
    settings = furokuya_isolation.config_file
    settings.mkdir(parents=True)
    window = opened()
    try:
        wait_until(lambda: window.host.configShown)
        assert "will not save them over it unless you save Settings" in find(window, "noticeConfig").property("rest")
        assert window.host.dialogs.top() is None
        click(find(window, "configDismiss"))
        wait_until(lambda: not window.host.configShown)
    finally:
        close(window)
    assert settings.is_dir()


def test_the_notice_fits_the_smallest_window(furokuya_isolation):
    damaged(furokuya_isolation)
    window = opened()
    try:
        resize(window, 800, 480)
        wait_until(lambda: window.host.configShown)
        strip, button = find(window, "noticeConfig"), find(window, "configDismiss")

        def inside() -> bool:
            edge = strip.mapRectToScene(strip.boundingRect())
            return button.height() >= 44 and edge.right() <= 800 and edge.contains(button.mapRectToScene(button.boundingRect()))

        wait_until(inside)
        for text in strip.findChildren(type(strip)):
            assert not text.property("truncated")
    finally:
        close(window)
