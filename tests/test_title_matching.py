"""Only a clear match gives a new non-Steam game a title from the catalogue; else it keeps its folder's name."""

from types import SimpleNamespace

import pytest

from vnpatchmanager.non_steam_manager import NonSteamManager

TITLES = ["NG", "Air", "Loop", "Sample Hearts", "Sample Hearts 2", "Night Story Red", "Night Story Blue", "Sample", "サンプル 物語"]


@pytest.fixture
def manager():
    catalogue = {str(900001 + i): {"vn_id": f"v{i}", "vn_title": title} for i, title in enumerate(TITLES)}
    return NonSteamManager(None, SimpleNamespace(bundled_db=catalogue), SimpleNamespace())


def _match(manager, *names):
    found = manager.match_vn_metadata(*names)
    return found["title"], found["vndb_id"] is not None


@pytest.mark.parametrize("name", [
    "Killing Game", "Air Combat", "Best Loop Ever", "Hairspray", "My Sample Collection",
    "Sample Hearts 3", "Sample Hearts III", "Night Story",
])
def test_a_title_that_is_only_somewhere_in_the_name_is_no_match(manager, name):
    title, matched = _match(manager, name)
    assert not matched
    assert title.lower() == name.lower()


@pytest.mark.parametrize("name, title", [
    ("Sample Hearts", "Sample Hearts"),
    ("Sample_Hearts_v1.2", "Sample Hearts"),
    ("SampleHearts [JP]", "Sample Hearts"),
    ("Sample Hearts Deluxe", "Sample Hearts"),
    ("The Sample Hearts", "Sample Hearts"),
    ("Sample Hearts 2 ver.1.03", "Sample Hearts 2"),
    ("Night Story Red DX", "Night Story Red"),
    ("サンプル 物語 完全版", "サンプル 物語"),
    ("air", "Air"),
])
def test_a_clear_match_gives_the_title(manager, name, title):
    assert _match(manager, name) == (title, True)


def test_the_executable_helps_only_when_its_name_says_something(manager):
    assert _match(manager, "Data", "SampleHearts.exe") == ("Sample Hearts", True)
    for exe in ("game.exe", "Start.exe", "ng.exe", "sample tool.exe"):
        assert _match(manager, "Data", exe) == ("Data", False)


@pytest.mark.parametrize("name, cleaned", [
    ("Sample VN v1.2", "Sample VN"), ("Sample_VN_ver_1.02b", "Sample VN"), ("Sample V", "Sample V"), ("Dev 2", "Dev 2"),
])
def test_version_numbers_are_removed_whole(name, cleaned):
    assert NonSteamManager.clean_folder_name(name) == cleaned
