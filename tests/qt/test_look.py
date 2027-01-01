"""Text is measured with the package font, and pictures are read from the old folder."""

from furokuya.qt.files import package_file
from furokuya.qt.look import Font, first_lines, letter_cover, text_width, wrapped


def test_package_files_stay_in_the_old_folder():
    font = package_file("fonts", "ZenKakuGothicNew-Medium.ttf")
    assert font.is_file()
    assert font.parts[-3:] == ("gui", "fonts", "ZenKakuGothicNew-Medium.ttf")


def test_text_wraps_on_the_package_font():
    font = Font(16)
    assert text_width(font, "Sample VN") > 0
    assert text_width(font, "Sample VN") < text_width(font, "Sample VN Sample VN")
    lines = wrapped(font, "Sample VN is a longer title than the line", 40)
    assert len(lines) > 1
    short = first_lines(font, "Sample VN is a longer title than the line", 80, 1)
    assert short.endswith("…")
    cover = letter_cover("Sample VN", (180, 270))
    assert cover.size == (180, 270)
