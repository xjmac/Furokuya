"""Furoko on the covers of games without art, and behind the title of a game without a wide picture."""

import pytest
from PIL import ImageChops

from furokuya.qt import furoko
from furokuya.qt.covers import CoverProvider
from PySide6.QtCore import QSize

COVER = (150, 202)
GAMES = [str(900001 + number) for number in range(60)]


def test_every_look_is_used_and_has_its_pictures():
    looks = {furoko.look_name(app_id) for app_id in GAMES}
    assert looks == {look.name for look in furoko._LOOKS}
    provider = CoverProvider()
    for look in looks:
        image = provider.requestImage(look, QSize(), QSize(*COVER))
        assert not image.isNull() and (image.width(), image.height()) >= COVER
        app_id = next(app_id for app_id in GAMES if furoko.look_name(app_id) == look)
        stage, ground = (furoko.backdrop(app_id, (1280, 352), with_her) for with_her in (True, False))
        assert stage.size == ground.size == (1280, 352)
        # Only her place differs. A page can take her away without a jump at the title.
        left = ImageChops.difference(stage, ground).reduce(8).point(lambda v: 255 * (v > 20)).getbbox()[0]
        assert left > 640 // 8


def test_a_game_keeps_its_cover():
    assert [furoko.look_name(app_id) for app_id in ("900001", "900002", "900003")] == ["painter", "sign", "sleep"]


@pytest.mark.parametrize("title", ["Sample", "Sample VN With a Very Long Title " * 4, "サンプル", "長い題名の作品" * 12, "W" * 200])
def test_the_title_is_in_what_she_says(title):
    assert furoko.titled_cover(title, COVER).tobytes() != furoko.titled_cover("", COVER).tobytes()
    font, lines = furoko._title_lines(title, 504)
    assert 1 <= len(lines) <= 3 and all(font.getlength(line) <= 504 for line in lines)
    assert "".join(lines).endswith("…") == (len(title) > 60)


def test_a_title_with_kanji_gets_the_font_that_has_them():
    assert furoko._title_font("サンプル VN", 40).getname() != furoko._title_font("題名", 40).getname()


@pytest.mark.parametrize("pose", [furoko.PATCHING, furoko.WORRIED, furoko.QUESTION, furoko.DONE])
def test_she_stands_in_front_of_the_picture_at_its_full_height(pose):
    image, width = furoko.in_front(pose, 352)
    assert image.height <= 352 and 0 < width < 640 and image.mode == "RGBA"
