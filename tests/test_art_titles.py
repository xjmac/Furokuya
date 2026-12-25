"""Art that is searched by name belongs to the game of that name, or there is none."""

import json
import re

import pytest

from vnpatchmanager.cover_art_manager import CoverArtManager
from vnpatchmanager.patch_titles import find_title, without_edition
from vnpatchmanager.steamgriddb_client import SteamGridDBClient, find_game


@pytest.mark.parametrize(
    "title, other",
    [
        ("Sample Bloom", "SAMPLE BLOOM"),
        ("Sample™ Bloom!", "Sample Bloom"),
        ("Sample;Bloom", "Sample Bloom"),
        ("SampleBloom", "Sample Bloom"),
        ("Ｓａｍｐｌｅ　Ｂｌｏｏｍ", "Sample Bloom"),
        ("Sample Bloom ～First Light～", "Sample Bloom -First Light-"),
        ("Sample Bloom Vol. 2", "Sample Bloom II"),
        ("Sample Bloom 2", "Sample Bloom Volume 2"),
        ("サンプルの花", "サンプルの花"),
        ("サンプルの花 完全版", "サンプルの花"),
        ("Sample Bloom Deluxe Edition", "Sample Bloom"),
        ("Sample Bloom: The Complete Edition", "Sample Bloom"),
        ("Sample Bloom - 10th Anniversary Edition", "Sample Bloom"),
        ("Sample Bloom (All-Ages Version)", "Sample Bloom"),
        ("Sample Bloom HD Remaster", "Sample Bloom"),
        ("Sample Bloom: Director's Cut", "Sample Bloom"),
        ("Sample Bloom [English] v1.02", "Sample Bloom"),
        ("Sample Bloom", "Sample Bloom - Limited Edition"),
        ("Sample Bloom - Dreams of the Garden Edition -", "Sample Bloom"),
        ("Final Edition", "Final Edition"),
    ],
)
def test_one_title_in_two_spellings(title, other):
    assert find_title(title, [["Something Else"], ["Another", None, other]]) == 1


@pytest.mark.parametrize(
    "title, other",
    [
        ("Sample Bloom", "Sample Bloom 2"),
        ("Sample Bloom 3", "Sample Bloom 2"),
        ("Sample Bloom Vol. 1", "Sample Bloom Vol. 2"),
        ("Sample Bloom", "Sample Bloom After Story"),
        ("Sample", "Sample Bloom"),
        ("Bloom", "Sample Bloom"),
        ("Final Edition", "Limited Edition"),
        ("", ""),
        ("!!!", "???"),
    ],
)
def test_two_titles(title, other):
    assert find_title(title, [[other]]) is None


def test_the_closest_spelling_wins_over_the_first_result():
    assert find_title("Sample Bloom HD", [["Sample Bloom"], ["Sample Bloom HD"]]) == 1
    assert find_title("Sample Bloom", [["Sample Bloom HD"], ["Sample Bloom"], ["SAMPLE BLOOM"]]) == 1


def test_a_title_is_never_cut_to_nothing():
    assert without_edition("Final Edition") == "final edition"
    assert without_edition("Sample Bloom Final Edition HD") == "sample bloom"


# ------------------------------------------------------------ VNDB


class Response:
    def __init__(self, status=404, data=None):
        self.status_code, self._data, self.content = status, data, b""

    def json(self):
        return self._data


class Vndb:
    """Finds the entries that have every word of the search in one title, as VNDB does."""

    def __init__(self, *entries):
        self.entries, self.asked = entries, []

    def get(self, url, headers=None, timeout=None):
        return Response()

    def post(self, url, json=None, headers=None, timeout=None):
        self.asked.append(json)
        kind, _is, wanted = json["filters"]
        words = re.findall(r"\w+", str(wanted).casefold())
        found = [
            entry for entry in self.entries
            if (entry["id"] == wanted if kind == "id" else any(
                all(word in name.casefold() for word in words) for name in entry["names"]
            ))
        ]
        return Response(200, {"results": [
            {key: value for key, value in entry.items() if key != "names"} for entry in found
        ]})


def _entry(number, title, **more):
    names = [title, *([more["alttitle"]] if "alttitle" in more else []), *more.get("aliases", []),
             *(name for item in more.get("titles", []) for name in item.values() if name)]
    return {"id": f"v{number}", "title": title, "image": {"url": f"https://t.vndb.org/{number}.jpg"}, "names": names, **more}


def _cover(tmp_path, *entries, **asked):
    vndb = Vndb(*entries)
    url = CoverArtManager(tmp_path / "covers", vndb).fetch_vndb_cover(**asked)
    return url and url.rsplit("/", 1)[1], vndb.asked


FAN_DISC = _entry(1, "Sample Bloom Fan Disc")


def test_the_first_result_is_not_taken_for_the_game(tmp_path):
    assert _cover(tmp_path, FAN_DISC, title="Sample Bloom")[0] is None
    assert _cover(tmp_path, FAN_DISC, _entry(2, "Sample Bloom"), title="Sample Bloom")[0] == "2.jpg"


@pytest.mark.parametrize(
    "more", [{"alttitle": "Sample Bloom"}, {"aliases": ["SB", "Sample Bloom"]}, {"titles": [{"title": "Sample Bloom", "latin": None}]},
             {"titles": [{"title": "サンプルの花", "latin": "Sample Bloom"}]}],
)
def test_every_title_of_an_entry_counts(tmp_path, more):
    assert _cover(tmp_path, FAN_DISC, _entry(2, "Sanpuru no Hana", **more), title="Sample Bloom")[0] == "2.jpg"


def test_the_search_asks_for_the_closest_and_for_all_titles(tmp_path):
    _url, asked = _cover(tmp_path, title="Sample Bloom")
    assert len(asked) == 1 and asked[0]["sort"] == "searchrank"
    for field in ("title", "alttitle", "aliases", "titles.title", "titles.latin", "image.url"):
        assert field in asked[0]["fields"].split(", ")


def test_an_edition_that_vndb_does_not_have_is_searched_without_it(tmp_path):
    url, asked = _cover(tmp_path, FAN_DISC, _entry(2, "Sample Bloom"), title="Sample Bloom Deluxe Edition")
    assert url == "2.jpg" and [query["filters"][2] for query in asked] == ["Sample Bloom Deluxe Edition", "sample bloom"]


def test_a_known_id_needs_no_title(tmp_path):
    url, asked = _cover(tmp_path, FAN_DISC, _entry(2, "Sample Bloom"), vn_id="v1", title="Something Else")
    assert url == "1.jpg" and len(asked) == 1 and "sort" not in asked[0]


# ------------------------------------------------------------ SteamGridDB


class Grid:
    def __init__(self, *names):
        self.names, self.asked = names, []

    def get(self, url, headers=None, timeout=None, json=None):
        self.asked.append(url)
        if "/search/" in url:
            return Response(200, {"success": True, "data": [{"id": n, "name": name} for n, name in enumerate(self.names, 1)]})
        found = re.search(r"/game/(\d+)", url)
        if found:
            return Response(200, {"success": True, "data": [{"url": f"https://art.invalid/{found[1]}"}]})
        return Response()

    post = get


@pytest.mark.parametrize("kind", ["cover", "hero"])
def test_automatic_art_from_steamgriddb_is_that_of_the_game(tmp_path, kind):
    for names, wanted in ((["Sample Bloom 2"], None), (["Sample Bloom 2", "Sample Bloom"], "2")):
        session = Grid(*names)
        manager = CoverArtManager(tmp_path / str(len(names)), session, SteamGridDBClient("key", session=session))
        getattr(manager, f"download_{kind}")("900001", game_data={"name": "Sample Bloom: Deluxe Edition"})
        fetched = {url.rsplit("/", 1)[1] for url in session.asked if "art.invalid" in url}
        assert fetched == ({wanted} if wanted else set())


def test_a_shortcut_id_is_not_asked_for():
    session = Grid("Sample Bloom")
    client = SteamGridDBClient("key", session=session)
    assert find_game(client, "3000000000", "Sample Bloom") == (1, [])
    assert not any("/games/steam/" in url for url in session.asked)
    assert json.dumps(find_game(client, "3000000000", "Other")[1]) == '[{"id": 1, "name": "Sample Bloom"}]'
