"""Steam finds a shortcut's art and launch option by an id made from its Exe and name.

The numbers were worked out apart from VNPM, with a bit by bit CRC-32 of
``"<exe>"<name>`` in UTF-8 and the highest bit set. A formula that only agrees
with itself would leave art and options under ids Steam does not use.
"""

import pytest

from scripts import add_to_steam
from vnpatchmanager import non_steam_manager

KNOWN = [
    ("/games/sample/Sample.exe", "Sample VN", 2947020764, -1347946532),
    ("/games/sämple/ゲーム.exe", "サンプル", 3093335047, -1201632249),
    ("/opt/vnpm/bin/vnpm", "VN Patch Manager", 3305116407, -989850889),
]


@pytest.mark.parametrize("quote", ["", '"'], ids=["plain", "quoted"])
@pytest.mark.parametrize("exe, name, appid, signed", KNOWN)
def test_known_app_ids(exe, name, appid, signed, quote):
    path = f"{quote}{exe}{quote}"
    assert non_steam_manager.calculate_shortcut_appid(path, name) == (signed, appid)
    assert add_to_steam.calculate_shortcut_appid(path, name) == (signed, str(appid))
