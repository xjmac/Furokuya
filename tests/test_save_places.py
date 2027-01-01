"""Where a game keeps its saves: what is found, and what is left to the user."""

import os

import pytest
import vdf

from furokuya import save_places
from furokuya.save_places import ANYWHERE, GAME, HOME, PREFIX, STEAM, Place, files_in, look, place_at, refusal, roots_of, shown

USER = "users/steamuser"


@pytest.fixture
def box(tmp_path, monkeypatch):
    """A game with a Proton folder as Proton makes it."""
    home = tmp_path / "home"
    drive = tmp_path / "compatdata" / "pfx" / "drive_c"
    for name in ("Documents", "Saved Games", "AppData/Roaming/Microsoft/Windows", "AppData/Local/Microsoft", "AppData/Local/Temp", "AppData/LocalLow"):
        (drive / USER / name).mkdir(parents=True)
    write(drive / USER / "AppData/Roaming/Microsoft/Windows/save.sav")
    (drive / USER / "My Documents").symlink_to("Documents")
    (drive / USER / "Documents" / "My Music").symlink_to(home / "Music")
    write(home / "Music" / "save.sav")
    (tmp_path / "game").mkdir()
    write(tmp_path / "game" / "game.exe")
    monkeypatch.setenv("HOME", str(home))
    (tmp_path / "steam").mkdir()
    return tmp_path


def write(path, when=1_700_000_000, text="x"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    os.utime(path, (when, when))


def roots(box):
    return roots_of(box / "game", box / "compatdata", box / "steam")


def found(box, title="Lantern Vow", steam_id=""):
    return look(roots(box), title, steam_id)


def test_nothing_is_found_where_nothing_is(box):
    assert found(box).candidates == () and found(box).sure == ()
    assert look(roots_of(None, None, None), "Lantern Vow").candidates == ()


@pytest.mark.parametrize("name, place", [
    ("savedata/data01.ksd", Place(GAME, "savedata")),
    ("www/save/file1.rpgsave", Place(GAME, "www/save")),
    ("UserData/BGI.gdb", Place(GAME, "UserData")),
    ("save1.dat", Place(GAME, "", named=True)),
    ("Save01.rvdata2", Place(GAME, "", named=True)),
    ("lantern_sf.sav", Place(GAME, "", named=True)),
])
def test_the_folder_of_the_game(box, name, place):
    write(box / "game" / name)
    write(box / "game" / "gui" / "save" / "button.png")
    looked = found(box)
    assert looked.sure == (place,) and looked.candidates[0].files == 1 and looked.candidates[0].newest == 1_700_000_000


@pytest.mark.parametrize("name, place, sure", [
    ("Documents/Lantern Vow/config.dat", "Documents/Lantern Vow", True),  # the name of the game
    ("Documents/Paper Works/Vow/save001.bin", "Documents/Paper Works/Vow", True),
    ("Saved Games/Vow/a.sav", "Saved Games/Vow", True),
    ("AppData/Local/Vow/Saved/SaveGames/1.sav", "AppData/Local/Vow/Saved/SaveGames", True),
    ("AppData/Local/Vow/User Data/Default/Local Storage/leveldb/000003.log", "AppData/Local/Vow/User Data", True),
    ("AppData/Roaming/Paper Works/settings.ini", "AppData/Roaming/Paper Works", False),
])
def test_the_windows_folders(box, name, place, sure):
    write(box / "compatdata/pfx/drive_c" / USER / name)
    looked = found(box)
    assert [candidate.places for candidate in looked.candidates] == [(Place(PREFIX, f"{USER}/{place}"),)]
    assert bool(looked.sure) is sure


def test_ren_py_writes_each_save_twice(box):
    """It loads the newer of the two, so a backup of only one could not bring an older save back."""
    write(box / "game" / "game" / "saves" / "1-1-LT1.save")
    write(box / "compatdata/pfx/drive_c" / USER / "AppData/Roaming/RenPy/Vow-123/1-1-LT1.save")
    assert found(box).sure == (Place(GAME, "game/saves"), Place(PREFIX, f"{USER}/AppData/Roaming/RenPy/Vow-123"))


def test_ren_py_on_linux_shares_a_folder_with_other_games(box):
    write(box / "game" / "renpy" / "__init__.py")
    write(box / "home" / ".renpy" / "Other-1" / "persistent")
    assert found(box).candidates == ()
    write(box / "home" / ".renpy" / "LanternVow-1600000000" / "persistent")
    assert found(box).sure == (Place(HOME, ".renpy/LanternVow-1600000000"),)
    write(box / "game" / "game" / "options.rpy", text='define config.save_directory = "Other-1"\n')
    assert found(box).sure == (Place(HOME, ".renpy/Other-1"),)


def test_unity_notes_the_names_of_its_folder(box):
    write(box / "game" / "Vow_Data" / "app.info", text="Paper Works\nVow")
    low = box / "compatdata/pfx/drive_c" / USER / "AppData/LocalLow/Paper Works/Vow"
    write(low / "Player.log")
    assert found(box).candidates == ()  # a log is no save
    write(low / "data.bin")
    assert found(box).sure == (Place(PREFIX, f"{USER}/AppData/LocalLow/Paper Works/Vow"),)
    write(box / "home" / ".config/unity3d/Paper Works/Vow/data.bin")
    looked = found(box)
    assert looked.sure == () and len(looked.candidates) == 2


def test_several_places_are_left_to_the_user_with_the_newest_first(box):
    write(box / "game" / "savedata" / "1.ksd", 1_700_000_000)
    write(box / "compatdata/pfx/drive_c" / USER / "Documents" / "Lantern Vow" / "1.dat", 1_700_000_500)
    write(box / "compatdata/pfx/drive_c" / USER / "AppData" / "Local" / "Engine" / "x.ini", 1_700_000_900)
    looked = found(box)
    assert looked.sure == ()
    assert [candidate.places[0].path for candidate in looked.candidates] == [f"{USER}/Documents/Lantern Vow", "savedata", f"{USER}/AppData/Local/Engine"]


def test_steam_says_which_files_are_in_its_cloud(box):
    drive = box / "compatdata/pfx/drive_c" / USER
    write(drive / "AppData/Roaming/Paper Works/slot.bin")
    write(drive / "AppData/Roaming/Engine/x.ini")
    write(drive / "Documents/loose.bin")
    cloud = box / "steam" / "userdata" / "1001" / "900001"
    listed = {"900001": {"ChangeNumber": "4", "Paper Works/slot.bin": {"root": "4"}, "loose.bin": {"root": "2"}, "../x/y": {"root": "1"}, "gone/x": {"root": "1"}}}
    write(cloud / "remotecache.vdf", text=vdf.dumps(listed))
    assert found(box).sure == ()
    assert found(box, steam_id="900001").sure == (Place(PREFIX, f"{USER}/AppData/Roaming/Paper Works"),)
    write(cloud / "remotecache.vdf", text=vdf.dumps({"900001": {"one.dat": {"root": "0"}}}))
    write(cloud / "remote" / "one.dat")
    place = Place(STEAM, "1001/900001/remote")
    assert found(box, steam_id="900001").sure == (place,) and shown(place) == ("Steam Cloud", "in Steam's folder")
    write(cloud / "remotecache.vdf", text="{{{")
    assert found(box, steam_id="900001").sure == ()


def test_what_a_browser_makes_again_is_left_out(box):
    data = box / "game" / "User Data"
    for name in ("Default/Local Storage/000003.log", "Default/GPUCache/data_1", "Default/Cache/data_0", "Default/cache2/x", ".furokuya-restore-1/0"):
        write(data / name)
    assert set(files_in(Place(GAME, "User Data"), data)) == {"Default/Local Storage/000003.log", "Default/cache2/x"}


def test_a_folder_that_cannot_be_read_is_no_empty_one(box, monkeypatch):
    write(box / "game" / "savedata" / "deep" / "1.ksd")
    scandir = os.scandir

    def refuse(path):
        if str(path).endswith("deep"):
            raise PermissionError(13, "Permission denied", str(path))
        return scandir(path)

    monkeypatch.setattr(save_places.os, "scandir", refuse)
    with pytest.raises(PermissionError):
        files_in(Place(GAME, "savedata"), box / "game" / "savedata")


def test_a_chosen_folder_is_kept_by_where_it_is(box):
    ours = roots(box)
    assert place_at(box / "game" / "data" / "sv", ours) == Place(GAME, "data/sv")
    assert place_at(box / "game", ours) == Place(GAME, "", named=True)
    assert place_at(box / "compatdata/pfx/drive_c" / USER / "My Documents" / "x", ours) == Place(PREFIX, f"{USER}/My Documents/x")
    assert place_at(box / "home" / "saves", ours) == Place(HOME, "saves")
    assert place_at(box / "card" / "saves", ours) == Place(ANYWHERE, str(box / "card" / "saves"))
    assert shown(Place(PREFIX, f"{USER}/Documents/Vow")) == ("Documents/Vow", "in the game's Proton folder")


def test_a_folder_with_other_things_cannot_be_chosen(box):
    ours = roots(box)
    write(box / "game" / "data" / "sv" / "1.bin")
    write(box / "home" / "Documents" / "letter.txt")
    write(box / "home" / "vow" / "1.bin")
    for good in (box / "game" / "data" / "sv", box / "home" / "vow", box / "compatdata/pfx/drive_c" / USER / "Documents"):
        assert refusal(good, ours) == ""
    write(box / "game" / "data" / "voice.xp3")
    for bad in (box / "game", box / "game" / "data", box, box / "home", box / "home" / "Documents", box / "compatdata/pfx/drive_c",
                box / "compatdata/pfx/drive_c/users", box / "steam" / "userdata", "/", "/usr/lib"):
        assert refusal(type(box)(bad), ours), bad
    write(box / "game" / "save1.dat")
    assert refusal(box / "game", ours) == ""
