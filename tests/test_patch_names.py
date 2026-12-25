"""Which game the name of a patch folder or archive means."""

import json

import pytest

from vnpatchmanager.archive_types import first_volumes
from vnpatchmanager.patch_titles import NO_MATCH, TitleIndex

VN = "900001"
OTHER = "900002"


def index(tmp_path, installed=None, database=None, owned=None) -> TitleIndex:
    """``installed`` and ``owned`` are ``{app id: Steam name}``."""
    path = tmp_path / "db.json"
    path.write_text(json.dumps(database or {}), encoding="utf-8")

    def games(names, there):
        return {app_id: {"name": name, "is_installed": there} for app_id, name in (names or {}).items()}

    titles = TitleIndex(games(installed, True), {**games(owned, False), **games(installed, True)}, path)
    titles.load_database()
    return titles


def candidates(match):
    return [app_id for app_id, _name in match.candidates]


def volumes(count, **extra):
    """One VNDB title with several Steam apps and the patches of all of them, the way VNDB lists volumes."""
    releases = [{"title": f"Sample VN Vol. {n} - 18+ Patch"} for n in range(1, count + 1)]
    return {
        str(900000 + n): {"vn_title": "Sample VN", "has_18plus_en_patch": True, "patch_releases": releases, **extra}
        for n in range(1, count + 1)
    }


# ------------------------------------------------ names


@pytest.mark.parametrize("name", [
    "Sample VN", "sample_vn", "Sample VN.zip", "Sample VN.tar.gz", "Sample VN.7z.001", "Sample™ VN®", "[Sample] VN",
    "Sample “VN”", "Sample ＶＮ", "Sample VN Uncensored", "Sample VN Uncensor Patch", "Sample VN Adult Patch",
    "Sample VN Restoration Patch", "Sample VN v1.2", "Sample VN Patch v1.2b.7z", "Sample VN [English]",
    "Sample VN (English Patch) [v1.2]", "Sample VN English Translation", "Sample_VN_R18patch.zip",
    "Sample VN - 18+ DLC", "Sample VN R-18", "SampleVN", "SampleVN_Patch.zip", "VN Sample",
    "Sample VN Perfect Edition", "Sample VN.part1.rar",
])
def test_what_is_added_to_a_title_does_not_hide_it(tmp_path, name):
    assert index(tmp_path, {VN: "Sample VN"}).match(name).app_id == VN


@pytest.mark.parametrize("title, name", [
    ("Sample VN Vol. 2", "Sample VN Vol.02 Patch.zip"),
    ("Sample VN Vol. 2", "Sample_VN_Volume_2_R18patch.zip"),
    ("Sample VN Vol. 2", "SampleVN Vol2"),
    ("Sample VN Vol. 2", "Sample VN Vol. II"),
    ("Sample VN 5.5", "Sample VN 5.5 v1.2"),
    ("Sample VN II", "Sample VN 2 [English].7z"),
    ("Sample VN V", "Sample VN 5"),
    ("Uncensored Edition", "Uncensored Edition"),
    ("Adult Patch", "Adult Patch.zip"),
    ("Version 2", "Version 2"),
    ("★", "★"),
    ("Sample Sample VN", "Sample Sample VN"),
])
def test_part_numbers_and_odd_titles_still_match(tmp_path, title, name):
    assert index(tmp_path, {VN: title}).match(name).app_id == VN


@pytest.mark.parametrize("title", ["Sample Bloom Vol.2", "Sample Bloom Part II", "Sample Bloom Ch. 2: Night"])
def test_a_bare_number_means_the_labelled_part(tmp_path, title):
    end = ": Night" if "Night" in title else ""
    titles = index(tmp_path, {VN: title, OTHER: title.replace("2", "3").replace("II", "III")})
    for name in (f"Sample Bloom 2{end} Patch.zip", f"Sample Bloom II{end}.zip", f"Sample_Bloom_02{end} [English].7z"):
        assert titles.match(name).app_id == VN
    for name in (f"Sample Bloom{end}.zip", f"Sample Bloom 4{end}.zip", f"Sample Bloom 1{end}.zip", "2.zip", "Patch 2.zip"):
        assert titles.match(name) == NO_MATCH


def test_a_bare_number_never_means_another_volume_of_the_title(tmp_path):
    database = volumes(3)
    for app_id, number in (("900001", "I"), ("900002", "II"), ("900003", "III")):
        titles = index(tmp_path, {app_id: f"Sample VN Vol. {number}"}, database)
        for other in ("I", "II", "III", "1", "2", "3"):
            match = titles.match(f"Sample VN {other} Patch.zip")
            fits = other in (number, str(len(number)))
            assert match.app_id == (app_id if fits else None)
            assert app_id not in candidates(match)


def test_the_game_with_exactly_that_number_comes_first(tmp_path):
    titles = index(tmp_path, {VN: "Sample VN Vol. 2", OTHER: "Sample VN 2"})
    assert titles.match("Sample VN 2 Patch.zip").app_id == OTHER
    assert titles.match("Sample VN Vol. 2 Patch.zip").app_id == VN


def test_a_bare_number_that_fits_two_labels_is_asked_about(tmp_path):
    titles = index(tmp_path, {VN: "Sample VN Vol. 2", OTHER: "Sample VN Ch. 2"})
    assert candidates(titles.match("Sample VN 2.zip")) == [VN, OTHER]


@pytest.mark.parametrize("title, name", [
    ("Sample VN", "Sample Sample VN"), ("Sample VN", "Sample"), ("Sample VN", "Patch v1.2"),
    ("Sample 1 Part 2", "Sample 2 Part 1"), ("NG", "N G"), ("Sample VN", "Sample VN 3"), ("Sample VN 2", "Sample VN 3"),
])
def test_another_name_is_not_a_match(tmp_path, title, name):
    match = index(tmp_path, {VN: title}).match(name)
    assert match.app_id is None and not match.candidates


@pytest.mark.parametrize("order", [(VN, OTHER), (OTHER, VN)])
def test_an_exact_title_wins_over_a_shortened_one(tmp_path, order):
    names = {VN: "Sample VN Perfect Edition", OTHER: "Sample VN"}
    titles = index(tmp_path, {app_id: names[app_id] for app_id in order})
    assert titles.match("Sample VN.zip").app_id == OTHER
    assert titles.match("Sample VN Perfect Edition").app_id == VN


def test_steam_in_a_title_is_not_dropped_before_the_whole_title_was_tried(tmp_path):
    titles = index(tmp_path, {VN: "Steam Sample", OTHER: "Sample"})
    assert titles.match("Steam Sample Patch.zip").app_id == VN


# ------------------------------------------------ volumes of one VNDB title


def test_a_patch_goes_to_the_volume_it_names(tmp_path):
    titles = index(tmp_path, {"900001": "Sample VN Vol. 1", "900002": "Sample VN Vol. 2"}, volumes(2))
    assert titles.match("Sample VN Vol. 2 Patch.zip").app_id == "900002"
    assert titles.match("Sample VN Vol. 1").app_id == "900001"


def test_a_patch_for_another_volume_is_never_offered(tmp_path):
    titles = index(tmp_path, {"900001": "Sample VN Vol. 1"}, volumes(2))
    match = titles.match("Sample VN Vol. 2 - 18+ Patch")
    assert match.app_id is None
    assert "900001" not in candidates(match)


def test_the_volume_counts_beside_a_sequel_number(tmp_path):
    releases = [{"title": "Sample VN 2 Vol. 3 Patch"}]
    titles = index(tmp_path, {VN: "Sample VN 2 Vol. 1"}, {VN: {"vn_title": "Sample VN 2", "patch_releases": releases}})
    match = titles.match("Sample VN 2 Vol. 3 Patch")
    assert match.app_id is None and not match.candidates


def test_an_installed_game_is_preferred_to_its_siblings(tmp_path):
    for app_id in ("900001", "900002", "900003"):
        titles = index(tmp_path, {app_id: "Sample VN"}, volumes(3))
        assert titles.match("Sample VN Patch.zip").app_id == app_id


def test_an_installed_volume_is_preferred_to_one_that_is_only_owned(tmp_path):
    names = {"900001": "Sample VN Vol. 1", "900002": "Sample VN Vol. 2"}
    for app_id, other in (("900001", "900002"), ("900002", "900001")):
        titles = index(tmp_path, {app_id: names[app_id]}, volumes(2), owned={other: names[other]})
        assert titles.match("Sample VN Patch.zip").app_id == app_id


def test_then_an_owned_one_then_one_with_a_known_patch(tmp_path):
    database = volumes(3)
    assert index(tmp_path, None, database, owned={"900003": "Sample VN"}).match("Sample VN").app_id == "900003"
    for app_id in ("900001", "900002"):
        database[app_id]["has_18plus_en_patch"] = False
    assert index(tmp_path, None, database).match("Sample VN").app_id == "900003"


def test_several_games_that_fit_are_all_named_and_none_is_chosen(tmp_path):
    titles = index(tmp_path, {"900001": "Sample VN Red", "900002": "Sample VN Blue"}, volumes(3))
    match = titles.match("Sample VN Patch.zip")
    assert match.app_id is None
    assert match.candidates == (("900001", "Sample VN Red"), ("900002", "Sample VN Blue"))


def test_the_game_steam_calls_exactly_that_wins_among_installed_siblings(tmp_path):
    titles = index(tmp_path, {"900001": "Sample VN", "900002": "Sample VN Append"}, volumes(2))
    assert titles.match("Sample VN Patch.zip").app_id == "900001"


def test_a_number_the_game_does_not_bear_out_is_asked_about(tmp_path):
    titles = index(tmp_path, {"900002": "Sample VN"}, volumes(2))
    match = titles.match("Sample VN Vol. 2 - 18+ Patch")
    assert match.app_id is None
    assert candidates(match) == ["900002"]


def test_the_first_piece_of_an_archive_may_be_part_one(tmp_path):
    titles = index(tmp_path, {VN: "Sample VN", OTHER: "Sample VN Part 1"})
    assert sorted(candidates(titles.match("Sample VN.part1.rar"))) == [VN, OTHER]
    assert index(tmp_path, {VN: "Sample VN Part 2"}, volumes(2)).match("Sample VN.part1.rar").app_id is None


@pytest.mark.parametrize("title", ["Sample VN Part 2", "Sample VN Vol. 2", "Sample VN 2", "Sample VN II"])
def test_a_later_piece_of_an_archive_is_asked_about_even_when_the_part_fits(tmp_path, title):
    titles = index(tmp_path, {VN: title, OTHER: "Sample VN"})
    for name in ("Sample VN.part2.rar", "Sample_VN Patch [English].part02.RAR"):
        match = titles.match(name)
        assert match.app_id is None and candidates(match) == [VN]


def test_a_later_piece_with_a_joined_name(tmp_path):
    match = index(tmp_path, {VN: "Sample VN Part 2", OTHER: "Sample VN"}).match("SampleVN.part2.rar")
    assert match.app_id is None and candidates(match) == [VN]


@pytest.mark.parametrize("name", ["Sample VN.part2.rar", "Sample VN.part3.rar", "Sample VN.part12.rar"])
def test_a_later_piece_of_an_archive_is_not_for_a_title_without_that_part(tmp_path, name):
    titles = index(tmp_path, {VN: "Sample VN", OTHER: "Sample VN Part 1"}, {"900003": {"vn_title": "Sample VN 4"}})
    assert titles.match(name) == NO_MATCH


# ------------------------------------------------ split archives


def test_the_volumes_of_one_archive_are_one():
    names = ["Sample VN.part01.rar", "Sample VN.part02.rar", "Sample Two.Part2.rar", "b.zip", "b.r00", "readme.txt"]
    assert first_volumes(names) == {
        "Sample VN.part01.rar": "Sample VN.rar", "Sample Two.Part2.rar": "Sample Two.Part2.rar", "b.zip": "b.zip",
    }


def test_later_volumes_without_a_first_one_keep_their_numbers():
    names = ["Sample VN.part2.rar", "Sample VN.part3.rar"]
    assert first_volumes(names) == {name: name for name in names}
