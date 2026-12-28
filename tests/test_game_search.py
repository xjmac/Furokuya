"""Which file starts a game, and which games there are in the user's folders."""

import threading
from types import SimpleNamespace

import pytest

from furokuya import game_search
from furokuya.config_manager import ConfigManager
from furokuya.game_files import starting_files


def make(root, *files):
    for file in files:
        path = root / file
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"MZ")
    return root


def search(*roots, known=(), answers=None):
    found = game_search.find_games(list(roots), set(known), answers or {}, threading.Event())
    return {str(game.folder.relative_to(game.root)): [path.name for path in game.files] for game in found}


@pytest.mark.parametrize("folder, files, folders, expected", [
    ("Unity VN", ["notification_helper.exe", "UnityVN.exe", "UnityCrashHandler64.exe"], ["UnityVN_Data"], ["UnityVN.exe"]),
    ("Other name", ["Launcher.exe", "Tale.exe"], ["Tale_Data"], ["Tale.exe"]),
    ("Renpy VN", ["story.exe", "story.py", "story.sh", "pythonw.exe"], ["renpy"], ["story.exe"]),
    ("Renpy VN", ["story.py", "story.sh"], ["renpy"], ["story.sh"]),
    ("Siglus", ["SiglusEngine.exe", "Tool.exe", "Scene.pck"], [], ["SiglusEngine.exe"]),
    ("Maker", ["Game.exe", "Extra.exe", "Game.rgss3a"], [], ["Game.exe"]),
    ("Sample no Uta", ["samplenouta.exe", "extra.exe"], [], ["samplenouta.exe"]),
    ("Sample", ["本編.exe", "設定.exe", "アンインストール.exe", "環境設定.exe"], [], ["本編.exe"]),
    ("Sample", ["b.exe", "a.exe"], [], ["a.exe", "b.exe"]),
    ("Sample", ["install.sh", "setup.exe", "dxwebsetup.exe", "settings.exe"], [], []),
    ("Settings of the Heart", ["heart.exe"], [], ["heart.exe"]),
])
def test_the_file_that_starts_it(folder, files, folders, expected):
    assert starting_files(folder, files, folders) == expected


def test_finds_games_at_every_depth_but_not_in_other_games(tmp_path):
    make(tmp_path, "One/one.exe", "One/tools/other.exe", "Maker/Two/v1.0/two.exe", "Three/bin/start.exe", "Papers/readme.txt")
    assert search(tmp_path) == {"One": ["one.exe"], "Maker/Two/v1.0": ["two.exe"], "Three": ["start.exe"]}


def test_loose_programs_beside_the_games_are_no_game(tmp_path):
    assert search(make(tmp_path / "Games", "tool.exe", "One/one.exe")) == {"One": ["one.exe"]}
    assert search(make(tmp_path / "Tale", "Tale.exe", "Tale_Data/x")) == {".": ["Tale.exe"]}


def test_a_folder_that_is_named_twice_is_searched_once(tmp_path):
    make(tmp_path, "Set/One/one.exe")
    assert len(search(tmp_path, tmp_path / "Set")) == 1


def test_leaves_out_what_steam_has(tmp_path):
    make(tmp_path, "One/one.exe", "Two/bin/two.exe", "Three/three.exe", "loose.exe")
    known = game_search.in_steam({
        "1": {"is_non_steam": True, "exe_path": str(tmp_path / "Two/bin/two.exe"), "path": tmp_path / "Two/bin"},
        "2": {"is_non_steam": False, "path": tmp_path / "One"},
        "3": {"is_non_steam": True, "exe_path": str(tmp_path / "loose.exe"), "path": tmp_path},
        "4": {"path": None},
    })
    assert list(search(tmp_path, known=known)) == ["Three"]


def test_what_the_user_said_before_counts(tmp_path):
    make(tmp_path, "One/one.exe", "One/better.exe", "Two/two.exe", "Three/three.exe")
    answers = {
        str(tmp_path / "One"): {"file": str(tmp_path / "One/better.exe")},
        str(tmp_path / "Two"): {"no_game": True},
        str(tmp_path / "Three"): {"file": str(tmp_path / "Three/gone.exe")},
    }
    assert search(tmp_path, answers=answers) == {"One": ["better.exe"], "Three": ["three.exe"]}


def test_the_title_may_be_the_name_of_the_folder_around(tmp_path):
    make(tmp_path, "Sample VN/v1.0/game.exe")
    game, = game_search.find_games([tmp_path], set(), {}, threading.Event())
    known = SimpleNamespace(match_vn_metadata=lambda name, _file="": {"title": name, "vndb_id": "v1" if name == "Sample VN" else None})
    assert game_search.match(known, game)["title"] == "Sample VN"
    nothing = SimpleNamespace(match_vn_metadata=lambda name, _file="": {"title": name, "vndb_id": None})
    assert game_search.match(nothing, game)["title"] == "v1.0"


def test_answers_are_kept_and_forgotten(temp_config_dir, tmp_path):
    assert ConfigManager().note_game_answer(tmp_path, {"no_game": True})
    config = ConfigManager()
    assert config.game_answers() == {str(tmp_path): {"no_game": True}}
    assert config.note_game_answer(tmp_path, None) and config.note_game_answer(tmp_path, None)
    assert ConfigManager().game_answers() == {}


def test_damaged_settings_are_no_folders_and_no_answers(temp_config_dir):
    config = ConfigManager()
    config.config.update(game_folders=["/a", 7, ""], game_answers={"/a": 7})
    assert config.game_folders() == ["/a"] and config.game_answers() == {}
    config.config.update(game_folders="x", game_answers=[])
    assert config.game_folders() == [] and config.game_answers() == {}
