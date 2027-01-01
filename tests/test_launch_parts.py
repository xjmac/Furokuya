"""What each part of the launch options does, in plain words."""

import pytest

from furokuya import game_starter, launch_parts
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
