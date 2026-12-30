"""What each part of the launch options does, in plain words, and the page that says it."""

import pytest

from tests._window import APP_ID, texts
from tests.test_game_starter import app, open_page, steam, with_starter, write_options  # noqa: F401
from tests.test_proton_change import root  # noqa: F401
from furokuya import game_starter, launch_parts
from furokuya.gui.dialogs import open_overlays
from furokuya.launch_parts import FOR_THE_GAME, OTHERS, UNKNOWN, UNREADABLE
from furokuya.luna import luna_wrapper_path


def said(options, values=None, records=False):
    return [(part.text, part.means, part.ours) for part in launch_parts.parts(options, values or {}, records)]


GAME = ("%command%", "The game itself", None)


@pytest.mark.parametrize("options, found", [
    ("", []),
    ("-windowed  -x", [("-windowed  -x", FOR_THE_GAME, False)]),
    ('"open %command%', [('"open %command%', UNREADABLE, False)]),
    ("PROTON_USE_WINED3D=1 FOO='a b' %command%", [("PROTON_USE_WINED3D=1", "Older graphics mode", False), ("FOO='a b'", UNKNOWN, False), GAME]),
    ("PROTON_USE_WINED3D=0 %command% -w", [("PROTON_USE_WINED3D=0", "Newer graphics mode, as usual", False), GAME, ("-w", FOR_THE_GAME, False)]),
    ("gamescope -f -- env A=1  mangohud %command%", [("gamescope -f -- env A=1  mangohud", OTHERS, False), GAME]),
])
def test_each_part_in_plain_words(options, found):
    assert said(options) == found


def test_furokuyas_own_parts(tmp_path):
    options = f'gamemoderun "{luna_wrapper_path()}" "{game_starter.path()}" %command%'
    luna, starter = said(options, game_starter.JAPANESE, True)[1:3]
    assert luna[0] == "luna-launch" and luna[2] is True
    assert starter == ("furokuya-launch", "Turns on Japanese language and time and Proton's log for the next start", True)
    assert "nothing now" in said(options)[2][1]
    pieces = launch_parts.marked(options)
    assert "".join(text for text, _ours in pieces) == options
    assert [text for text, ours in pieces if ours] == [f'"{luna_wrapper_path()}"', f'"{game_starter.path()}"']


def test_the_page_explains_and_copies(app, tmp_path, steam):  # noqa: F811
    write_options(steam, with_starter())
    game_starter.change(APP_ID, game_starter.JAPANESE)
    page = open_page(app, tmp_path, steam)
    assert game_starter.turned_on(APP_ID)
    page.items[-1].press()
    explained = open_overlays(app)[-1]
    shown = texts(explained.scrim)
    assert "Turns on Japanese language and time" in shown and "Added by Furokuya" in shown and "Set by you" in shown
    explained.copy()
    assert app.clipboard_get() == with_starter()
    explained.go_back()
    assert open_overlays(app) == [page]
