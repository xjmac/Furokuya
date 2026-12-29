"""Inno Setup installers: which ones Furokuya recognises, and how it gets the program that unpacks them."""

import hashlib
import io
import struct
import tarfile
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
import requests

from tests._games import apply, game_record, make_game, make_patch
from tests.test_proton_staging import _library
from furokuya import inno_setup, patch_execution
from furokuya.exceptions import FurokuyaError, PatchExtractionError
from furokuya.patch_execution import PatchExecutionEngine
from furokuya.patch_repository import PatchRepository
from furokuya.steam_scanner import SteamScanner

VN = "900001"
STEP = {"type": "extract_inno_setup", "source": "setup.exe", "destination": "{game_dir}/"}


def installer(version="6.1.0", table_version=1, packed=b"") -> bytes:
    """The parts of an Inno Setup installer that say what it is: a program, its resources, the setup data."""
    head = b"MZ".ljust(60, b"\0") + struct.pack("<I", 64) + b"PE\0\0" + struct.pack("<HHIIIHH", 0x14C, 1, 0, 0, 0, 0, 0)
    resources, setup = 512, 1024 + len(packed)
    head += b".rsrc\0\0\0" + struct.pack("<IIII", 0, 0, 200, resources) + bytes(16)
    table = b"rDlPtS\xcd\xe6\xd7{\x0b*" + struct.pack("<I", table_version)
    table = table.ljust(32, b"\0") + struct.pack("<I", setup) if table_version == 1 else \
        table.ljust(40, b"\0") + struct.pack("<Q", setup)
    data = head.ljust(resources, b"\0") + b"icons" + table
    return data.ljust(1024, b"\0") + packed + f"Inno Setup Setup Data ({version}) (u)".encode().ljust(64, b"\0")


def reader(data: bytes):
    return lambda offset, size: data[offset:offset + size]


# ------------------------------------------------ recognising


@pytest.mark.parametrize("version, table, readable", [
    ("5.5.7", 1, True), ("6.1.0", 1, True), ("6.3.0", 1, False), ("6.4.0.1", 1, False), ("6.5.2", 2, False),
])
def test_an_installer_says_its_format(version, table, readable):
    found = inno_setup.quick_format(reader(installer(version, table)))
    assert found == tuple(map(int, version.split(".")))
    assert inno_setup.is_readable(found) is readable


def test_only_a_small_part_of_the_file_is_read():
    data, read = installer(packed=bytes(3_000_000)), []

    def count(offset, size):
        read.append(len(data[offset:offset + size]))
        return data[offset:offset + size]

    assert inno_setup.quick_format(count) == (6, 1, 0)
    assert sum(read) < 10_000


@pytest.mark.parametrize("data", [
    b"", b"MZ", b"MZ" + bytes(200), bytes(5000), installer()[:600], installer()[:560], installer()[:1024],
    installer().replace(b"Inno Setup Setup", b"Some Other Setup"), b"MZ".ljust(60, b"\0") + b"\xff" * 5000,
])
def test_another_or_a_broken_program_is_none(data, tmp_path):
    assert inno_setup.quick_format(reader(data)) is None
    path = tmp_path / "game.exe"
    path.write_bytes(data)
    assert inno_setup.file_format(path) is None


def test_a_file_on_this_computer_is_searched_whole(tmp_path):
    path = tmp_path / "old.exe"
    # Across the border of two blocks, without a table that says where to look.
    path.write_bytes(b"MZ" + bytes(inno_setup._BLOCK - 12) + b"Inno Setup Setup Data (4.0.5)")
    assert inno_setup.file_format(path) == (4, 0, 5)


# ------------------------------------------------ the scan


@pytest.fixture
def scan(tmp_path):
    root = tmp_path / "Patches"
    root.mkdir()
    games = {VN: {"name": "Sample VN", "is_installed": True}}
    no_database = Path("no-database.json")

    def run(files):
        for name, data in files.items():
            (root / name).parent.mkdir(parents=True, exist_ok=True)
            (root / name).write_bytes(data)
        repo = PatchRepository(
            SimpleNamespace(config={"mode": "local", "local_path": str(root)}), bundled_db_path=no_database
        )
        scanner = "furokuya.steam_scanner.SteamScanner."
        with patch(scanner + "get_installed_games", return_value=games), \
                patch(scanner + "get_owned_games", return_value=games), \
                patch.object(PatchRepository, "find_database_file", staticmethod(lambda _path=None: no_database)):
            repo.refresh_patches()
        return repo

    return run


@pytest.mark.parametrize("name", ["Sample VN/setup.exe", "Sample VN R18 Patch.exe", "Stuff/SampleVN_Setup_v1.1.EXE"])
def test_the_scan_offers_an_installer(scan, name):
    (step,) = scan({name: installer()}).available_patches[VN]["actions"]
    assert (step["type"], step["source"]) == ("extract_inno_setup", Path(name).name)


def test_an_installer_that_is_too_new_runs_with_proton(scan):
    (step,) = scan({"Sample VN/setup.exe": installer("6.5.2", 2)}).available_patches[VN]["actions"]
    assert step["type"] == "run_proton_executable" and "/DIR={game_dir_win}" in step["args"]


def test_other_programs_are_not_offered(scan):
    assert scan({"Sample VN/game.exe": b"MZ" + bytes(5000), "Unknown/setup.exe": installer()}).available_patches == {}


def test_an_archive_comes_before_an_installer(scan):
    repo = scan({"Sample VN/a.exe": installer(), "Sample VN/b.zip": b"PK", "Sample VN/c.exe": installer()})
    assert repo.available_patches[VN]["actions"][0]["source"] == "b.zip"
    assert repo.unused_archives == {VN: ["a.exe", "c.exe"]}


def test_only_the_installer_and_its_volumes_are_copied(scan, tmp_path):
    repo = scan({
        "Sample VN Setup.exe": installer(), "sample vn setup-1.bin": b"1", "Sample VN Setup-2a.BIN": b"2",
        "Sample VN Setup.txt": b"x", "Other-1.bin": b"x",
    })
    source = patch_execution._LocalPatchSource(tmp_path / "Patches")
    plan = PatchExecutionEngine._plan_source_copy(repo.available_patches[VN]["actions"], source)
    assert [name for name, _kind in plan] == ["Sample VN Setup-2a.BIN", "Sample VN Setup.exe", "sample vn setup-1.bin"]


def test_an_installer_that_runs_gets_its_own_folder_whole(scan):
    new = installer("6.5.2", 2)
    assert scan({"Sample VN/setup.exe": new}).available_patches[VN]["actions"][0]["alone"] is False


def test_an_installer_that_runs_from_a_mixed_folder_is_copied_alone(scan):
    new = installer("6.5.2", 2)
    assert scan({"Sample VN.exe": new, "Other.zip": b"PK"}).available_patches[VN]["actions"][0]["alone"] is True


# ------------------------------------------------ the download

PROGRAM = b"""#!/bin/sh
mkdir -p "$3/app"; echo NEW > "$3/app/patch.xp3"
"""


@pytest.fixture
def release(tmp_path, monkeypatch):
    """What the two addresses answer. The real ones are never asked."""
    monkeypatch.setenv("FUROKUYA_TOOL_BIN", str(tmp_path / "share" / "bin"))
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    monkeypatch.setattr(patch_execution.shutil, "which", lambda _name: None)
    monkeypatch.setattr(inno_setup.platform, "machine", lambda: "x86_64")
    packed = io.BytesIO()
    with tarfile.open(fileobj=packed, mode="w:xz") as tar:
        for name, data in {"bin/amd64/innoextract": PROGRAM, "license/innoextract.LICENSE": b"terms"}.items():
            info = tarfile.TarInfo(f"{inno_setup._FOLDER}/{name}")
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    archive = packed.getvalue()
    monkeypatch.setattr(inno_setup, "ARCHIVE_SIZE", len(archive))
    monkeypatch.setattr(inno_setup, "ARCHIVE_SHA256", hashlib.sha256(archive).hexdigest())
    monkeypatch.setattr(inno_setup, "PROGRAM_SHA256", hashlib.sha256(PROGRAM).hexdigest())
    served = SimpleNamespace(answers=dict.fromkeys(inno_setup.URLS, archive), asked=[], archive=archive)

    class Answer:
        def __init__(self, data):
            self.data = data

        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            return None

        def raise_for_status(self):
            return None

        def iter_content(self, chunk_size):
            return (self.data[i:i + chunk_size] for i in range(0, len(self.data), chunk_size))

    def get(url, **_options):
        served.asked.append(url)
        answer = served.answers[url]
        if answer is None:
            raise requests.ConnectionError("no network")
        return Answer(answer)

    monkeypatch.setattr(inno_setup.requests, "get", get)
    served.folder = tmp_path / "share" / "bin"
    return served


def test_it_is_downloaded_once_when_a_patch_needs_it(tmp_path, release):
    game, logs = make_game(tmp_path), []
    data = make_patch(tmp_path, {"setup.exe": installer()}, [STEP])
    assert apply(tmp_path, game, data, logs) and apply(tmp_path, game, data)
    assert (game / "patch.xp3").read_text() == "NEW\n"
    assert release.asked == [inno_setup.URLS[0]]
    assert any("Downloading innoextract" in line for line in logs)
    assert sorted(path.name for path in release.folder.iterdir()) == ["innoextract", "innoextract.LICENSE"]


def test_the_other_address_is_asked_when_the_first_does_not_answer(release):
    release.answers[inno_setup.URLS[0]] = None
    assert Path(inno_setup.download(release.folder)).read_bytes() == PROGRAM
    assert release.asked == list(inno_setup.URLS)


@pytest.mark.parametrize("damage, reason", [
    (lambda _data: None, "the download did not work"),
    (lambda data: data[:-1], "the download was damaged"),
    (lambda data: data + b"x", "the download was damaged"),
])
def test_without_a_good_download_the_game_stays_as_it_is(tmp_path, release, damage, reason):
    release.answers = dict.fromkeys(inno_setup.URLS, damage(release.archive))
    game = make_game(tmp_path)
    before = sorted(path.relative_to(game) for path in game.rglob("*"))
    with pytest.raises(FurokuyaError, match=reason) as caught:
        apply(tmp_path, game, make_patch(tmp_path, {"setup.exe": installer()}, [STEP]))
    assert "Check the internet connection" in str(caught.value)
    assert sorted(path.relative_to(game) for path in game.rglob("*")) == before
    assert not release.folder.exists() or not list(release.folder.iterdir())


@pytest.mark.parametrize("data, message", [
    (installer("6.4.0.1"), "that innoextract 1.9 cannot read"),
    (b"MZ" + bytes(5000), "is not an installer made with Inno Setup"),
])
def test_nothing_is_downloaded_for_an_installer_it_cannot_unpack(tmp_path, release, data, message):
    with pytest.raises(FurokuyaError, match=message):
        apply(tmp_path, make_game(tmp_path), make_patch(tmp_path, {"setup.exe": data}, [STEP]))
    assert release.asked == []


def test_another_kind_of_computer_is_told_what_to_do(release, monkeypatch):
    monkeypatch.setattr(inno_setup.platform, "machine", lambda: "aarch64")
    with pytest.raises(PatchExtractionError, match="package manager"):
        inno_setup.download(release.folder)
    assert release.asked == []


# ------------------------------------------------ an installer without a patch.json


def recognized(tmp_path, release, script: str, logs: list):
    release.folder.mkdir(parents=True)
    (release.folder / "innoextract").write_text("#!/bin/sh\n" + script)
    (release.folder / "innoextract").chmod(0o755)
    game = make_game(tmp_path)
    data = make_patch(tmp_path, {"setup.exe": installer()}, [{**STEP, "recognized": True, "alone": True}])
    assert game_record(game)
    return apply(tmp_path, game, data, logs)


def test_the_user_is_told_to_check_the_game(tmp_path, release):
    logs: list = []
    assert recognized(tmp_path, release, 'mkdir "$3/app"; echo 1 > "$3/app/a.txt"\n', logs)
    assert any("unpacked setup.exe instead of running it" in line for line in logs)


def test_an_installer_with_files_for_an_unknown_place_changes_nothing(tmp_path, release):
    with pytest.raises(FurokuyaError, match="does not say plainly where its files belong"):
        recognized(tmp_path, release, 'mkdir "$3/tmp"; echo 1 > "$3/tmp/a.txt"\n', [])


# ------------------------------------------------ an installer in an archive

UNPACKS = 'mkdir "$3/app"; echo NEW > "$3/app/patch.xp3"\n'


def zipped(files: dict) -> bytes:
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as archive:
        for name, content in files.items():
            archive.writestr(name, content)
    return data.getvalue()


def apply_zip(tmp_path, release, files, script=UNPACKS, **step):
    release.folder.mkdir(parents=True)
    (release.folder / "innoextract").write_text("#!/bin/sh\n" + script)
    (release.folder / "innoextract").chmod(0o755)
    game, logs = make_game(tmp_path), []
    action = {"type": "extract_archive", "source": "p.zip", "destination": "{game_dir}/", "recognized": True, **step}
    apply(tmp_path, game, make_patch(tmp_path, {"p.zip": zipped(files)}, [action]), logs)
    return game, logs


def test_the_scan_marks_the_step_for_an_archive_as_its_own(scan):
    assert scan({"Sample VN.zip": b"PK"}).available_patches[VN]["actions"][0]["recognized"] is True


def test_an_installer_in_an_archive_is_unpacked_too(tmp_path, release):
    game, logs = apply_zip(tmp_path, release, {
        "Patch/Setup.exe": installer(), "Patch/Setup-1.bin": b"1", "Patch/Read me.txt": b"x", "__MACOSX/Patch/._a": b"x",
    })
    assert (game / "patch.xp3").read_text() == "NEW\n" and not (game / "Patch").exists()
    assert any("unpacked Setup.exe instead of running it" in line for line in logs)


@pytest.mark.parametrize("files", [
    {"game.exe": b"MZ" + bytes(5000), "readme.txt": b"x"}, {"data/script.dat": b"NEW"},
])
def test_an_archive_without_an_installer_is_copied_as_before(tmp_path, release, files):
    game, logs = apply_zip(tmp_path, release, files)
    assert all((game / name).read_bytes() == content for name, content in files.items())
    assert not any("installer" in line for line in logs)


def test_an_archive_with_other_files_is_copied_and_the_installer_named(tmp_path, release):
    game, logs = apply_zip(tmp_path, release, {"tools/setup.exe": installer(), "patch.xp3": b"FILE"})
    assert (game / "patch.xp3").read_bytes() == b"FILE" and (game / "tools/setup.exe").exists()
    assert any("also holds an installer, setup.exe" in line for line in logs)


def test_of_several_installers_the_user_has_to_choose(tmp_path, release):
    with pytest.raises(FurokuyaError, match="several installers: English.exe, French.exe"):
        apply_zip(tmp_path, release, {"English.exe": installer(), "French.exe": installer()})
    assert not (tmp_path / "SampleVN" / "English.exe").exists()


def test_a_patch_json_still_gets_what_it_asks_for(tmp_path, release):
    game, _logs = apply_zip(tmp_path, release, {"setup.exe": installer()}, recognized=False)
    assert (game / "setup.exe").exists() and not (game / "patch.xp3").exists()


@pytest.mark.parametrize("fails", [False, True])
def test_a_new_installer_in_an_archive_runs_and_cannot_touch_the_installed_game(tmp_path, monkeypatch, fails):
    seen = tmp_path / "seen.txt"
    # Writes into a file that is there, as some installers do. It must not be the one of the installed game.
    lib, game, _proton, src = _library(tmp_path, f"""
echo "$@" > "{seen}"
cat "{tmp_path}/Library/steamapps/common/SampleVN/data.xp3" >> "{seen}"
for last; do :; done
folder="$(printf '%s' "${{last#/DIR=Z:}}" | tr '\\\\' /)"
printf CHANGED > "$folder/data.xp3"
cat "{tmp_path}/Library/steamapps/common/SampleVN/data.xp3" >> "{seen}"
exit {int(fails)}
""")
    (src / "p.zip").write_bytes(zipped({"setup.exe": installer("6.5.2", 2)}))
    data = {"steam_app_id": VN, "patch_source_dir": str(src), "actions": [
        {"type": "extract_archive", "source": "p.zip", "destination": "{game_dir}/", "recognized": True},
    ]}
    record = {**game_record(game), "library_path": str(lib), "steam_app_id": VN}
    monkeypatch.setattr(patch_execution, "PATCH_SOURCE_ROOT", tmp_path / "cache" / "patch-sources")
    monkeypatch.setattr(SteamScanner, "get_steam_root", lambda: lib)
    manager = SimpleNamespace(config={"mode": "local"})
    if fails:
        with pytest.raises(FurokuyaError):
            PatchExecutionEngine.apply_patch(record, data, manager, lambda _line: None)
    else:
        assert PatchExecutionEngine.apply_patch(record, data, manager, lambda _line: None)
    assert (game / "data.xp3").read_bytes() == (b"ORIGINAL-DATA" if fails else b"CHANGED")
    assert "/VERYSILENT" in seen.read_text() and "setup.exe" in seen.read_text()
    assert seen.read_text().endswith("ORIGINAL-DATAORIGINAL-DATA")
    assert not (game / "setup.exe").exists()


@pytest.mark.parametrize("has_program", [True, False])
def test_the_muv_luv_patch_gets_the_name_the_game_reads_and_leaves_its_program(tmp_path, release, has_program):
    game = make_game(tmp_path)
    if has_program:
        (game / "muvluv16.exe").write_text("STEAM")
    release.folder.mkdir(parents=True)
    (release.folder / "innoextract").write_text(
        '#!/bin/sh\nmkdir "$3/app"; echo NEW > "$3/app/muvluv16.rio.drcruo1"; printf OLD > "$3/app/muvluv16.exe"\n'
    )
    (release.folder / "innoextract").chmod(0o755)
    step = {"type": "extract_inno_setup", "source": "MuvLuv_DirectorsCut.exe", "destination": "{game_dir}/",
            "recognized": True}
    apply(tmp_path, game, make_patch(tmp_path, {"MuvLuv_DirectorsCut.exe": installer()}, [step]), [])
    assert (game / "muvluv16.rio.ruo1").read_text() == "NEW\n"
    assert not (game / "muvluv16.rio.drcruo1").exists()
    assert (game / "muvluv16.exe").read_text() == ("STEAM" if has_program else "OLD")
