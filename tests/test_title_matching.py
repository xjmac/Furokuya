"""Only a clear match gives a new non-Steam game a title from the catalogue; else it keeps its folder's name."""

from types import SimpleNamespace

import pytest

from furokuya.non_steam_manager import NonSteamManager

TITLES = ["NG", "Air", "Loop", "Sample Hearts", "Sample Hearts 2", "Night Story Red", "Night Story Blue", "Sample", "サンプル 物語"]


@pytest.fixture
def manager():
    catalogue = {str(900001 + i): {"vn_id": f"v{i}", "vn_title": title} for i, title in enumerate(TITLES)}
    return NonSteamManager(None, SimpleNamespace(cache={}, catalog_state=lambda: (), get_cached_vns=lambda: catalogue), SimpleNamespace())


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


def test_the_title_on_steam_finds_the_novel_and_is_the_title():
    """VNDB's own title is often the Japanese one in Latin letters."""
    catalogue = {}
    scanner = SimpleNamespace(cache={}, catalog_state=lambda: len(catalogue), get_cached_vns=lambda: catalogue)
    manager = NonSteamManager(None, scanner, SimpleNamespace())
    assert not _match(manager, "Sample Lantern")[1]
    catalogue["900100"] = {"vn_id": "v100", "vn_title": "Mihon no Akari", "steam_title": "Sample Lantern"}
    assert _match(manager, "Sample Lantern") == ("Sample Lantern", True)
    assert _match(manager, "Sample Lantern Deluxe") == ("Sample Lantern", True)
    assert _match(manager, "Mihon no Akari") == ("Mihon no Akari", True)


def test_a_title_on_steam_that_two_novels_share_names_none():
    catalogue = {
        str(900100 + n): {"vn_id": f"v{n}", "vn_title": f"Mihon {word}", "steam_title": "Sample Bundle"}
        for n, word in enumerate(("Akari", "Kaze"))
    }
    manager = NonSteamManager(None, SimpleNamespace(cache={}, catalog_state=lambda: (), get_cached_vns=lambda: catalogue), SimpleNamespace())
    assert not _match(manager, "Sample Bundle")[1]


def test_an_add_on_gives_way_to_its_game():
    catalogue = {
        "900100": {"vn_id": "v1", "vn_title": "Sample Lantern", "steam_title": "Sample Lantern 18+ Patch", "is_addon": True},
        "900101": {"vn_id": "v1", "vn_title": "Sample Lantern", "is_addon": False},
    }
    manager = NonSteamManager(None, SimpleNamespace(cache={}, catalog_state=lambda: (), get_cached_vns=lambda: catalogue), SimpleNamespace())
    assert manager.match_vn_metadata("Sample Lantern")["matched_app_id"] == "900101"


ALIASED = {
    "900100": {"vn_id": "v1", "vn_title": "Mihon no Akari", "other_titles": ["見本の灯", "Sample Lantern", "Specimen Light", "MNA2", "Both Lights"]},
    "900101": {"vn_id": "v2", "vn_title": "Mihon no Kaze", "other_titles": ["Sample Wind", "Both Lights"]},
}


@pytest.mark.parametrize("name, novel", [
    ("Sample Lantern", "v1"), ("Specimen_Light [EN] v1.1", "v1"), ("見本の灯", "v1"), ("sample wind", "v2"),
    ("MNA2", None),  # too short to say which game it is
    ("Both Lights", None),  # two novels
    ("Sample Lantern Festival", None),  # only the whole alias counts
])
def test_a_game_is_found_by_an_alias_or_a_title_in_another_language(name, novel):
    manager = NonSteamManager(None, SimpleNamespace(cache={}, catalog_state=lambda: (), get_cached_vns=lambda: ALIASED), SimpleNamespace())
    assert manager.match_vn_metadata(name)["vndb_id"] == novel


def _with_titles(*novels):
    catalogue = {str(900001 + i): {"vn_id": f"v{i}", **novel} for i, novel in enumerate(novels)}
    return NonSteamManager(None, SimpleNamespace(catalog_state=lambda: (), get_cached_vns=lambda: catalogue), SimpleNamespace())


@pytest.mark.parametrize("known", [
    {"vn_title": "Lantern & Harbor"}, {"vn_title": "Lantern and Harbor"},
    {"vn_title": "Akari", "steam_title": "Lantern & Harbor"}, {"vn_title": "Akari", "other_titles": ["Lantern & Harbor"]},
])
@pytest.mark.parametrize("name", ["Lantern And Harbor", "Lantern & Harbor", "lantern_and_harbor", "Lantern Harbor"])
def test_and_is_the_same_as_the_sign_for_it(known, name):
    assert _match(_with_titles(known), name)[1]


def test_only_the_word_and_is_left_out():
    assert not _match(_with_titles({"vn_title": "Sandy Island"}), "Sy Isl")[1]


def test_two_novels_that_differ_only_in_and_are_told_apart_or_left_alone():
    manager = _with_titles({"vn_title": "Lantern Harbor"}, {"vn_title": "Lantern and Harbor"})
    assert manager.match_vn_metadata("Lantern and Harbor")["vndb_id"] == "v1"
    assert manager.match_vn_metadata("Lantern Harbor")["vndb_id"] == "v0"
    manager = _with_titles({"vn_title": "A", "other_titles": ["Lantern Harbor"]}, {"vn_title": "B", "other_titles": ["Lantern & Harbor"]})
    assert manager.match_vn_metadata("Lantern and Harbor")["vndb_id"] is None
