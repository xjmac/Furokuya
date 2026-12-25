"""Which files in a game folder are the player's saves.

Only names can tell: visual novel engines keep saves inside the game folder, in
folders and files that have customary names. All matching ignores case, and
folder names also ignore spaces, ``_`` and ``-`` (``Save Data``, ``save_data``).
"""

import re
from pathlib import PurePosixPath
from typing import Union

_SAVE_DIRS = frozenset({
    "save", "saves", "savedata", "savegame", "savegames", "savefile", "savefiles", "savedgames",
    "sav", "userdata",
})
# Interface art and scripts for the save screen also live in folders called
# "save", for example Ren'Py's gui/save/. Below one of these it is not a save.
_ASSET_DIRS = frozenset({
    "gui", "ui", "interface", "theme", "themes", "skin", "skins",
    "image", "images", "img", "graphic", "graphics", "gfx", "picture", "pictures", "art",
    "sprite", "sprites", "texture", "textures", "bgimage", "fgimage",
    "audio", "sound", "sounds", "bgm", "voice", "voices", "font", "fonts",
    "script", "scripts", "scenario",
})
# Ren'Py, many Japanese engines, LiveMaker, RPG Maker MV and MZ.
_SAVE_SUFFIXES = (".save", ".sav", ".lsv", ".rpgsave", ".rmmzsave")
# RPG Maker XP, VX, VX Ace, 2000 and 2003. Other files with these endings are game data.
_NUMBERED_SAVE = re.compile(r"save\d+\.(rxdata|rvdata2?|lsd)")
# NScripter keeps its saves and read markers directly in the game folder.
_ROOT_SAVE = re.compile(r"save\d+\.dat|envdata|nscr[fl]log\.dat|kidoku\.dat")


def is_save_path(relative_path: Union[str, PurePosixPath]) -> bool:
    """True for a save (or a save folder): no patch overwrites it, and a restore
    leaves it in place."""
    parts = PurePosixPath(str(relative_path).replace("\\", "/").lower()).parts
    if not parts:
        return False
    name = parts[-1]
    if name.endswith(_SAVE_SUFFIXES) or _NUMBERED_SAVE.fullmatch(name):
        return True
    if len(parts) == 1 and _ROOT_SAVE.fullmatch(name):
        return True
    for part in parts:
        folder = re.sub(r"[ _-]", "", part)
        if folder in _SAVE_DIRS:
            return True
        if folder in _ASSET_DIRS:
            return False
    return False
