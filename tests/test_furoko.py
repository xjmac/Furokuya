"""Furoko on the covers of games without art, and in front of the picture of a game."""

import pytest
from PIL import Image, ImageChops

from furokuya.gui import furoko

COVER = (150, 202)
GAMES = [str(900001 + n) for n in range(60)]


def test_every_look_is_used_and_has_its_pictures():
    looks = {furoko._look_of(app_id) for app_id in GAMES}
    assert looks == set(furoko._LOOKS)
    for look in looks:
        app_id = next(app_id for app_id in GAMES if furoko._look_of(app_id) == look)
        assert furoko.cover(app_id, COVER).size == COVER
        assert furoko.cover(app_id, (132, 56)).size == (132, 56)
        stage, ground = (furoko.backdrop(app_id, (1280, 352), with_her) for with_her in (True, False))
        assert stage.size == ground.size == (1280, 352)
        # Only her place differs. A page can take her away without a jump at the title.
        left, _top, _right, _bottom = ImageChops.difference(stage, ground).reduce(8).point(lambda v: 255 * (v > 20)).getbbox()
        assert left > 640 // 8


def test_a_game_keeps_its_cover():
    assert [furoko._look_of(app_id).name for app_id in ("900001", "900002", "900003")] == ["painter", "sign", "sleep"]
    assert furoko.cover("900001", COVER).tobytes() == furoko.cover("900001", COVER).tobytes()


@pytest.mark.parametrize("title", ["Sample", "Sample VN With a Very Long Title " * 4, "サンプル", "長い題名の作品" * 12, "W" * 200])
def test_the_title_is_in_what_she_says(title):
    assert furoko.titled_cover(title, COVER).tobytes() != furoko.titled_cover("", COVER).tobytes()
    font, lines = furoko._title_lines(title, 504)
    assert 1 <= len(lines) <= 3 and all(font.getlength(line) <= 504 for line in lines)
    assert "".join(lines).endswith("…") == (len(title) > 60)


def test_a_title_with_kanji_gets_the_font_that_has_them():
    assert furoko._title_font("サンプル VN", 40).getname() != furoko._title_font("題名", 40).getname()


@pytest.mark.parametrize("pose", [furoko.PATCHING, furoko.DONE, furoko.QUESTION, furoko.WORRIED])
def test_she_stands_at_the_right_and_leaves_the_title_alone(pose):
    picture = Image.new("RGB", (1280, 352), "white")
    left, top, right, bottom = ImageChops.difference(picture, furoko.standing_in(picture, pose)).getbbox()
    assert left > 640 and bottom == 352
    assert picture.getcolors() == [(1280 * 352, (255, 255, 255))]  # a copy
    flat = Image.new("RGB", (640, 80))
    assert furoko.standing_in(flat, pose) is flat
