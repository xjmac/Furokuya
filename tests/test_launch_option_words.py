"""The LunaTranslator wrapper is found and removed as a whole shell word.

Removing it must leave the command Steam ran before, or leave the text alone.
"""

from pathlib import Path

import pytest

from furokuya.launch_option_words import names_wrapper, split_words, strip_wrapper
from furokuya.steam_launch_options import insert_wrapper

W = Path("/srv/sample/furokuya/bin/luna-launch")


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (f'"{W}" %command%', ""),
        (f"'{W}' %command% -windowed", "%command% -windowed"),
        (f"{W} %command%", ""),
        (f'PROTON_LOG=1 LANG="ja_JP.UTF-8" "{W}" %command%', 'PROTON_LOG=1 LANG="ja_JP.UTF-8" %command%'),
        (f'gamemoderun "{W}" %command% -a', "gamemoderun %command% -a"),
        (f'gamescope -W 1280 -- "{W}" %command%', "gamescope -W 1280 -- %command%"),
        (f'"{W}" mangohud %command%', "mangohud %command%"),
        (f'"{W}" "{W}" %command% -a', "%command% -a"),
        (f'cd /tmp && "{W}" %command% > out.log', "cd /tmp && %command% > out.log"),
    ],
)
def test_wrapper_in_command_position_is_removed(text, expected):
    assert strip_wrapper(text, W) == expected


@pytest.mark.parametrize(
    "text",
    [
        f'bash "{W}" %command%',
        f'/usr/bin/env python3 "{W}" %command%',
        f"VAR={W} %command%",
        f'VAR="{W}" "{W}" %command%',
        f'bash -c "{W} %command%"',
        f'[ -x "{W}" ] && "{W}" %command%',
        f'%command% > "{W}"',
        f'"{W}" %command% --title "open',
    ],
)
def test_wrapper_anywhere_else_is_left_alone_and_still_reported(text):
    assert strip_wrapper(text, W) == text
    assert names_wrapper(strip_wrapper(text, W), W)


@pytest.mark.parametrize(
    "text",
    ["", "%command%", "  -a  -b ", f'"{W}-old" %command%', f"{W}.bak %command%", f'"/other{W}" %command%', '"open %command%'],
)
def test_text_without_the_wrapper_is_never_changed(text):
    assert not names_wrapper(text, W)
    assert strip_wrapper(text, W) == text


def test_home_spellings_are_recognised(monkeypatch):
    monkeypatch.setenv("HOME", "/srv/sample")
    for spelling in ('"$HOME/furokuya/bin/luna-launch"', "${HOME}/furokuya/bin/luna-launch", "~/furokuya/bin/luna-launch"):
        assert strip_wrapper(f"{spelling} %command% -a", W) == "%command% -a"
        assert insert_wrapper(f"{spelling} %command%", W) == f"{spelling} %command%"
        assert names_wrapper(f'bash -c "{spelling} %command%', W)
    # The shell does not fill in $HOME or ~ here, so this is another file.
    assert strip_wrapper("'$HOME/furokuya/bin/luna-launch' %command% -a", W) == "'$HOME/furokuya/bin/luna-launch' %command% -a"


def test_a_similar_path_does_not_stop_the_wrapper_from_being_added():
    assert insert_wrapper(f'"{W}-old" %command%', W) == f'"{W}-old" "{W}" %command%'


def test_split_words_follows_shell_quoting():
    words = split_words(r"""A=1 "a \"b\"" 'c d'e f\ g; h 2>&1""")
    assert words is not None
    assert [(w.value, w.command, w.redirect) for w in words] == [
        ("A=1", 0, False), ('a "b"', 0, False), ("c de", 0, False), ("f g", 0, False),
        ("h", 1, False), ("2", 1, False), ("1", 1, True),
    ]
    assert split_words("'open") is None
