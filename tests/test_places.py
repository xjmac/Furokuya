"""Where the file picker can look, what it shows of a folder, and what it suggests."""

import os
import threading
from pathlib import Path, PurePosixPath
from types import SimpleNamespace
from unittest.mock import patch

import pytest
import vdf

from furokuya import patch_repository, places
from furokuya.exceptions import PatchSourceError
from furokuya.places import File, Place

GO_ON = threading.Event()


@pytest.fixture
def device(furokuya_isolation, tmp_path, monkeypatch):
    """A home folder and a folder for drives."""
    media = tmp_path / "media"
    media.mkdir()
    monkeypatch.setattr(places, "_MEDIA", media)
    monkeypatch.setattr(places, "_OTHER_MOUNTS", ())
    monkeypatch.setattr(places, "_MOUNTS", tmp_path / "mounts")
    monkeypatch.setenv("USER", "deck")
    home = furokuya_isolation.home
    for name in ("Downloads", "Pictures", "Documents"):
        (home / name).mkdir(exist_ok=True)
    return home, media


def make(folder: Path, *names: str) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    for name in names:
        (folder / name).write_bytes(b"")
    return folder


def shown(found):
    return [(place.name, place.root) for place in found]


# ------------------------------------------------------------ places


def test_the_places_are_home_downloads_drives_and_steam_games(device, tmp_path):
    home, media = device
    card, disk = make(media / "deck" / "SDCARD"), make(media / "Old disk")
    (tmp_path / "mounts").write_text(
        f"/dev/mmcblk0p1 {card} ext4 rw 0 0\n/dev/sda1 {str(disk).replace(' ', chr(92) + '040')} ext4 rw 0 0\n",
        encoding="utf-8",
    )
    steam = tmp_path / "Steam"
    games = [make(library / "steamapps" / "common") for library in (steam, card)]
    listed = {str(number): {"path": str(path)} for number, path in enumerate((steam, card))}
    (steam / "steamapps" / "libraryfolders.vdf").write_text(vdf.dumps({"libraryfolders": listed}), encoding="utf-8")
    drives = [("SD card", card), ("Old disk", disk)]
    assert shown(places.device_places()) == [("Home", home), ("Downloads", home / "Downloads"), *drives]
    # Those on the card are in reach through the card.
    assert shown(places.device_places(steam))[4:] == [("Steam games", games[0])]
    hidden = make(card / ".steam" / "steamapps" / "common")
    listed["1"]["path"] = str(card / ".steam")
    (steam / "steamapps" / "libraryfolders.vdf").write_text(vdf.dumps({"libraryfolders": listed}), encoding="utf-8")
    assert shown(places.device_places(steam))[4:] == [("Steam games", games[0]), ("Steam games, SD card", hidden)]
    assert shown(places.device_places(steam, pictures=True))[0] == ("Pictures", home / "Pictures")


def test_a_desktop_folder_that_is_the_home_folder_is_no_place_of_its_own(device, monkeypatch):
    home, _media = device
    config = make(home / ".config")
    (config / "user-dirs.dirs").write_text('XDG_DOWNLOAD_DIR="$HOME/"\nXDG_PICTURES_DIR="$HOME/Bilder"\n', encoding="utf-8")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(config))
    make(home / "Bilder")
    assert shown(places.device_places(pictures=True)) == [("Pictures", home / "Bilder"), ("Home", home)]


def test_only_mounted_folders_of_mnt_are_drives(device, tmp_path, monkeypatch):
    mounts = tmp_path / "mnt"
    make(mounts / "plain")
    disk = make(mounts / "group" / "disk")
    monkeypatch.setattr(places, "_OTHER_MOUNTS", (mounts,))
    with patch("os.path.ismount", side_effect=lambda path: path == disk):
        assert places.drives() == [disk]


def test_subvolumes_of_btrfs_are_no_drives(device, tmp_path, monkeypatch):
    mounts = tmp_path / "mnt"
    disk, share, inner = make(mounts / "disk"), make(mounts / "My share"), make(mounts / "group" / "other")
    for name in ("@", "@home", "@snapshots"):
        make(disk / name)
    nested = make(disk / "second")
    lines = [
        ("/dev/sda2", disk), ("/dev/sda2", disk / "@home"), ("/dev/sdb1", nested), ("/dev/sdc1", inner),
        ("//nas.example/share", str(share).replace(" ", "\\040")),
    ]
    (tmp_path / "mounts").write_text("".join(f"{source} {path} x rw 0 0\n" for source, path in lines), encoding="utf-8")
    monkeypatch.setattr(places, "_OTHER_MOUNTS", (mounts,))
    # os.path.ismount says yes to every subvolume, because each has a device number of its own.
    with patch("os.path.ismount", return_value=True):
        assert places.drives() == [disk, nested, inner, share]


# ------------------------------------------------------------ listing


def test_a_folder_is_listed_by_name_without_hidden_and_other_files(tmp_path):
    for name in ("beta", "Alpha", ".hidden"):
        (tmp_path / name).mkdir()
    make(tmp_path, "b.ZIP", "a.7z", "notes.txt", ".c.zip", "set.part1.rar", "set.part2.rar")
    (tmp_path / "gone.zip").symlink_to(tmp_path / "nothing")
    listing = places.list_folder(tmp_path, ("*.zip", "*.7z", "*.rar"))
    assert [folder.name for folder in listing.folders] == ["Alpha", "beta"]
    assert [file.path.name for file in listing.files] == ["a.7z", "b.ZIP", "set.part1.rar", "set.part2.rar"]
    assert listing.archives == 3 and not listing.left_out  # the parts are one archive
    assert not places.list_folder(tmp_path).files


def test_a_long_list_is_cut_and_pictures_come_newest_first(tmp_path, monkeypatch):
    monkeypatch.setattr(places, "MAX_LISTED", 3)
    for number in range(5):
        path = tmp_path / f"{number}.png"
        path.write_bytes(b"")
        os.utime(path, (1000 + number, 1000 + number))
    by_name, newest = places.list_folder(tmp_path, ("*.png",)), places.list_folder(tmp_path, ("*.png",), newest=2)
    assert [file.path.name for file in by_name.files] == ["0.png", "1.png", "2.png"] and by_name.left_out
    assert [file.path.name for file in newest.files] == ["4.png", "3.png"] and newest.left_out


def test_texts():
    assert [places.count_text(count) for count in (1, 4)] == ["1 archive", "4 archives"]
    assert [places.size_text(size) for size in (12, 48_000_000, 3 * 1024**3)] == ["12 bytes", "46 MB", "3.0 GB"]


# ------------------------------------------------------------ suggestions


def test_folders_with_archives_are_suggested_the_fullest_first(device):
    home, media = device
    make(home / "Downloads", "one.zip")
    make(home / "Documents" / "VN patches", "a.zip", "b.7z", "c.part1.rar", "c.part2.rar")
    make(home / ".cache" / "x", "hidden.zip")
    make(home / "Games" / "steamapps" / "common" / "Sample VN", "data.zip")
    found = places.suggest_patch_folders([home, home / "Downloads", media], GO_ON)
    assert found == [(home / "Documents" / "VN patches", "3 archives"), (home / "Downloads", "1 archive")]


def test_a_folder_for_each_patch_suggests_the_one_around_them(device):
    home, _media = device
    for name in ("One", "Two", "Three"):
        make(home / "Patches" / name, "patch.zip")
        make(home / "Documents" / name, "scan.zip")
    found = places.suggest_patch_folders([home], GO_ON)
    assert found[0] == (home / "Patches", "3 archives")
    assert home / "Documents" not in [suggestion.folder for suggestion in found]


def test_games_that_are_not_in_steam_are_suggested(device):
    home, _media = device
    new = make(home / "Games" / "Sample VN", "unins000.exe", "SampleVN.exe")
    make(new / "tools", "extra.exe")
    known = make(home / "Games" / "Known VN", "KnownVN.exe")
    make(home / "Games" / "Installer", "setup.exe")
    make(home / "Downloads", "program.exe")
    assert places.suggest_game_folders([home, home / "Downloads"], [known], GO_ON) == [(new, "SampleVN.exe")]


def test_the_search_ends_when_it_is_told_to(device):
    home, _media = device
    make(home / "Patches", "a.zip")
    stop = threading.Event()
    stop.set()
    assert places.suggest_patch_folders([home], stop) == []


# ------------------------------------------------------------ a folder on a share

SHARE = {"smb_server": "nas.example", "smb_share": "VNShare", "smb_path": "Patches", "smb_username": "vnuser",
         "smb_password": "-".join(["sample", "credential"])}


@pytest.fixture
def share(monkeypatch):
    for name, empty in (("_smb_failed", set()), ("_smb_last_used", {}), ("_smb_logins", {}), ("_smb_in_use", 0)):
        monkeypatch.setattr(patch_repository, name, empty)
    with patch("smbclient.register_session") as login, patch("smbclient.reset_connection_cache"):
        yield login


def entry(name, folder=False, size=0):
    info = SimpleNamespace(file_attributes=0x10 if folder else 0, end_of_file=size, ea_size=0)
    return SimpleNamespace(name=name, smb_info=info)


def test_a_folder_of_a_share_is_listed(share):
    with patch("smbclient.scandir", return_value=[entry("Extras", True), entry("one.zip", size=5)]) as scandir:
        assert patch_repository.list_share_folder(SHARE) == (["Extras"], [("one.zip", 5)])
    scandir.assert_called_once_with(r"\\nas.example\VNShare\Patches")


def test_a_missing_folder_and_a_refused_login_are_told_apart(share):
    from smbprotocol.exceptions import LogonFailure, ObjectNameNotFound

    with patch("smbclient.scandir", side_effect=ObjectNameNotFound()), pytest.raises(PatchSourceError) as missing:
        patch_repository.list_share_folder(SHARE)
    assert missing.value.reason == "folder_missing"
    share.side_effect = LogonFailure()
    with pytest.raises(PatchSourceError) as refused:
        patch_repository.list_share_folder(SHARE)
    assert refused.value.reason == "login_refused" and SHARE["smb_password"] not in str(refused.value)


def test_without_smbprotocol_it_says_so():
    with patch.object(patch_repository, "smbclient", None), pytest.raises(PatchSourceError, match="smbprotocol"):
        patch_repository.list_share_folder(SHARE)


def test_a_place_holds_what_is_below_it():
    place = Place(places.SHARE, "share", "Network share")
    assert place.holds(PurePosixPath("/")) and place.holds(PurePosixPath("/a/b"))
    assert not Place(places.SUGGESTIONS, "star", "Suggestions").holds(PurePosixPath("/a"))
    assert places.arrange([], [File(PurePosixPath("/a.zip"), 1, 0.0)], ("*.zip",)).archives == 1
