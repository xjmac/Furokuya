"""Hiding games from the library, and showing them again."""

import json

from furokuya.config_manager import ConfigManager

A, B, C = "900001", "900002", "900003"


def test_adding_a_game_again_shows_it(temp_config_dir):
    config = ConfigManager()
    config.note_added_shortcut(7, "Sample VN")
    config.note_hidden_game("7", "Sample VN")
    config.note_added_shortcut(7, "Sample VN")
    assert ConfigManager().hidden_games() == {} and ConfigManager().added_shortcuts() == {"7": "Sample VN"}


def test_a_broken_record_hides_nothing(temp_config_dir):
    config = ConfigManager()
    config.update_and_save({"hidden_games": ["900001"]})
    assert config.hidden_games() == {}
    assert config.note_hidden_game(A, "Sample VN")
    saved = json.loads(temp_config_dir[1].read_text())
    assert saved["hidden_games"] == {A: "Sample VN"}
