"""The window opens at the same size the old one did."""

from furokuya.qt.app import screen_size
from furokuya.qt.geometry import Geometry, choose_geometry


def test_game_mode_fills_the_deck():
    assert choose_geometry(1920, 1080, game_mode=True) == Geometry(1280, 800, 800, 520, True)


def test_game_mode_does_not_go_beyond_a_screen_that_is_made_larger():
    assert choose_geometry(1024, 640, game_mode=True) == Geometry(1024, 640, 800, 520, True)
    assert choose_geometry(1, 1, game_mode=True) == Geometry(800, 520, 800, 520, True)


def test_a_small_screen_is_compact():
    assert choose_geometry(1280, 800, game_mode=False) == Geometry(1000, 610, 760, 480, False)
    assert choose_geometry(1920, 800, game_mode=False) == Geometry(1000, 610, 760, 480, False)
    assert choose_geometry(1000, 900, game_mode=False) == Geometry(1000, 610, 760, 480, False)


def test_a_large_screen_uses_the_default():
    assert choose_geometry(1920, 1080, game_mode=False) == Geometry(1060, 680, 800, 520, False)


def test_a_failed_read_uses_the_compact_rule():
    # The old window uses 1280×800 when the screen cannot be read, and that size is compact.
    assert choose_geometry(1280, 800, game_mode=False) == Geometry(1000, 610, 760, 480, False)


def test_a_missing_screen_reads_as_the_deck():
    class Missing:
        def primaryScreen(self):
            return None

    class Broken:
        def primaryScreen(self):
            raise RuntimeError("no screen")

    assert screen_size(Missing()) == (1280, 800)
    assert screen_size(Broken()) == (1280, 800)
