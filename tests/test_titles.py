"""Which title a game gets: the names VNDB has, and the setting."""

import pytest

from furokuya import novel_search, titles

ROW = {
    "id": "v900001", "title": "Kyonyuu Sample", "alttitle": "見本", "olang": "ja", "aliases": ["Honeydew Sample"],
    "titles": [
        {"lang": "de", "title": "Kyonyuu Sample", "official": False}, {"lang": "en", "title": "Fan Sample", "official": False},
        {"lang": "en", "title": "Funbag Sample", "official": True}, {"lang": "ja", "title": "見本", "latin": "Kyonyuu Sample"},
        {"lang": "xx", "title": "Other"}, 7, {"lang": "fr", "title": None},
    ],
}
NOVEL, = novel_search.read_novels({"results": [ROW]})


# ------------------------------------------------------------ the names


def test_the_names_and_what_they_are():
    assert [tuple(name) for name in NOVEL.names] == [
        ("Funbag Sample", "English"), ("Fan Sample", "English"), ("Kyonyuu Sample", "Japanese, in Latin letters"),
        ("見本", "Japanese"), ("Honeydew Sample", "Alias"), ("Other", "xx"),
    ]


@pytest.mark.parametrize("choice, asked, title", [
    (titles.ENGLISH, "", "Funbag Sample"), (titles.ROMANIZED, "", "Kyonyuu Sample"), (titles.ORIGINAL, "", "見本"),
    (titles.ENGLISH, "honeydew", "Honeydew Sample"), (titles.ORIGINAL, "kyonyuu sample", "Kyonyuu Sample"),
    (titles.ROMANIZED, "v900001", "Kyonyuu Sample"),
])
def test_what_was_searched_for_goes_before_the_setting(choice, asked, title):
    assert NOVEL._replace(asked=asked).title(choice) == title


def test_without_such_a_title_the_main_one_counts():
    bare, = novel_search.read_novels({"results": [{"id": "v1", "title": "Bare", "olang": "en"}]})
    assert [bare.title(choice) for choice in titles.CHOICES] == ["Bare"] * 3
    assert titles.chosen({"titles": "nonsense"}) == titles.ENGLISH
