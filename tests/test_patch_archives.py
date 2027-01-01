"""Patch archives, unpacked with the real 7z where it is installed."""

import base64
import os
import shutil
import subprocess
import tarfile
import time
import zipfile
import zlib
from pathlib import Path

import pytest

from tests._games import apply, make_game, make_patch, snapshot
from tests._rar5 import HARD_LINK, UNIX_LINK, Member, write_rar5
from furokuya.backup_manager import BackupManager
from furokuya.exceptions import PatchExtractionError, PatchSecurityError
from furokuya.patch_execution import PatchExecutionEngine

needs_7z = pytest.mark.skipif(shutil.which("7z") is None, reason="7z is not installed")

# What 7-Zip prints for an ordinary file in a RAR5 archive.
RAR5_FILE = "Path = data/script.dat\nFolder = -\nSize = 4\nAttributes =  -rw-r--r--\nSymbolic Link = \nHard Link = \n"


# A .7z with Windows attributes and no Unix modes, as 7-Zip on Windows writes it: the folders
# Extra, Extra/Archive and Extra/Empty, the file Extra/Archive/script.dat and the empty file
# Extra/marker.txt.
WINDOWS_7Z = base64.b64decode(
    "N3q8ryccAAS6gp4spAAAAAAAAAAWAAAAAAAAAFbMnWABAAluZXcgc2NyaXB0AOABFQCOXQAAgTMHrg/Ox1yBCQqQD15xueAptWQd"
    "vKDlwAdSAyqtUv20pTn9LdW/DqJLgizpuOSRnEgO764mbJBRCtk6OP7d1tex+S+5Eb7B8XRQxEz4YHN+/m4vko41PeJLS5omKcDK"
    "jfmwKNB1mq7tnUIPkPOBID+DAt1B0d+IUnEvPDalPTIwfD54L1z5Q/S0bdTgABcGDgEJgJYABwsBAAEhIQEYDIEWAAA="
)


def archive_patch(tmp_path: Path, name: str, **more) -> dict:
    """A patch that unpacks ``name`` from its folder into the game."""
    action = {"type": "extract_archive", "source": name, "destination": "{game_dir}/", **more}
    data = make_patch(tmp_path, {}, [action])
    Path(data["patch_source_dir"]).mkdir(parents=True, exist_ok=True)
    return data


def in_patch(data: dict, name: str) -> Path:
    return Path(data["patch_source_dir"]) / name


def write_zip(path: Path, files: dict) -> Path:
    with zipfile.ZipFile(path, "w") as archive:
        for name, payload in files.items():
            archive.writestr(name, payload)
    return path


@pytest.fixture
def tools(tmp_path, monkeypatch):
    """Puts shell scripts in the place of ``7z`` and ``innoextract``."""
    folder = tmp_path / "tools"
    folder.mkdir()
    monkeypatch.setenv("FUROKUYA_TOOL_BIN", str(folder))

    def write(name: str, body: str) -> None:
        (folder / name).write_text("#!/bin/sh\n" + body, encoding="utf-8")
        (folder / name).chmod(0o755)

    return write


# ---------------------------------------------------------------- links in RAR5 listings


@pytest.mark.parametrize("listing", [RAR5_FILE, RAR5_FILE.replace(" = \n", " =\n")])
def test_empty_link_fields_do_not_make_a_file_a_link(listing):
    (record,) = PatchExecutionEngine._parse_7z_records(listing)
    assert record["Path"] == "data/script.dat"
    assert PatchExecutionEngine._record_is_link(record) is False


@pytest.mark.parametrize("field", ["Symbolic Link", "Hard Link"])
def test_a_link_field_with_a_value_is_a_link(field):
    (record,) = PatchExecutionEngine._parse_7z_records(RAR5_FILE.replace(f"{field} = ", f"{field} = target"))
    assert PatchExecutionEngine._record_is_link(record) is True


@needs_7z
def test_a_rar5_patch_is_installed(tmp_path):
    game = make_game(tmp_path)
    data = archive_patch(tmp_path, "patch.rar")
    write_rar5(in_patch(data, "patch.rar"), Member("data/script.dat", b"TRANSLATED"), Member("音声.txt", b"voice"))

    assert apply(tmp_path, game, data) is True

    assert (game / "data" / "script.dat").read_bytes() == b"TRANSLATED"
    assert (game / "音声.txt").read_bytes() == b"voice"
    assert PatchExecutionEngine._archive_members(in_patch(data, "patch.rar")) == [
        ("data/script.dat", len(b"TRANSLATED"), zlib.crc32(b"TRANSLATED")),
        ("音声.txt", len(b"voice"), zlib.crc32(b"voice")),
    ]


@needs_7z
@pytest.mark.parametrize("kind", [UNIX_LINK, HARD_LINK])
def test_a_rar5_patch_with_a_link_is_refused(tmp_path, kind):
    game = make_game(tmp_path)
    before = snapshot(game)
    data = archive_patch(tmp_path, "patch.rar")
    write_rar5(in_patch(data, "patch.rar"), Member("a.txt", b"abc"), Member("b.txt", b"", kind, "a.txt"))

    with pytest.raises(PatchSecurityError, match="Archive member is a link: b.txt"):
        apply(tmp_path, game, data)
    assert snapshot(game) == before


@pytest.mark.skipif(shutil.which("unrar") is None, reason="unrar is not installed")
def test_the_rar5_files_of_these_tests_are_valid(tmp_path):
    archive = write_rar5(tmp_path / "a.rar", Member("data/script.dat", b"x"), Member("l", b"", HARD_LINK, "data/script.dat"))
    assert subprocess.run(["unrar", "t", str(archive)], capture_output=True).returncode == 0


# ---------------------------------------------------------------- a folder of its own for each step


def test_archives_with_the_same_name_do_not_mix(tmp_path):
    game = make_game(tmp_path)
    data = archive_patch(tmp_path, "patch.zip", destination="{game_dir}/first/")
    data["actions"].append({"type": "extract_archive", "source": "patch.tar", "destination": "{game_dir}/second/"})
    write_zip(in_patch(data, "patch.zip"), {"one.txt": b"1"})
    (tmp_path / "two.txt").write_bytes(b"2")
    with tarfile.open(in_patch(data, "patch.tar"), "w") as archive:
        archive.add(tmp_path / "two.txt", "two.txt")

    assert apply(tmp_path, game, data) is True

    assert [p.name for p in (game / "first").iterdir()] == ["one.txt"]
    assert [p.name for p in (game / "second").iterdir()] == ["two.txt"]


# Writes app/one.txt for one.exe, and two.txt without an app folder for two.exe.
TWO_INSTALLERS = """
case "$4" in
  *one.exe) mkdir -p "$3/app"; echo 1 > "$3/app/one.txt";;
  *) echo 2 > "$3/two.txt";;
esac
"""


def test_a_second_inno_installer_is_not_hidden_by_the_first(tmp_path, tools):
    tools("innoextract", TWO_INSTALLERS)
    game = make_game(tmp_path)
    data = make_patch(tmp_path, {"one.exe": b"MZ", "two.exe": b"MZ"}, [
        {"type": "extract_inno_setup", "source": name, "destination": "{game_dir}/"} for name in ("one.exe", "two.exe")
    ])
    assert apply(tmp_path, game, data) is True
    assert (game / "one.txt").is_file()
    assert (game / "two.txt").is_file()


def test_copying_the_patch_folder_does_not_copy_unpacked_files(tmp_path, tools):
    tools("innoextract", TWO_INSTALLERS)
    game = make_game(tmp_path)
    data = make_patch(tmp_path, {"one.exe": b"MZ"}, [
        {"type": "extract_archive", "source": "voices.zip", "destination": "{game_dir}/voices/"},
        {"type": "extract_inno_setup", "source": "one.exe", "destination": "{game_dir}/"},
        {"type": "copy_file", "source": ".", "destination": "{game_dir}/extra/"},
    ])
    write_zip(in_patch(data, "voices.zip"), {"a.ogg": b"a"})
    assert apply(tmp_path, game, data) is True
    assert sorted(p.name for p in (game / "extra").iterdir()) == ["one.exe", "voices.zip"]


def test_unpacked_files_are_inside_the_job_folder_the_sweep_knows(tmp_path, tools):
    seen = tmp_path / "seen"
    tools("innoextract", f'echo "$3" > "{seen}"; echo 1 > "$3/one.txt"')
    data = make_patch(tmp_path, {"one.exe": b"MZ"}, [
        {"type": "extract_inno_setup", "source": "one.exe", "destination": "{game_dir}/"},
    ])
    assert apply(tmp_path, make_game(tmp_path), data) is True
    cache = tmp_path / "cache" / "patch-sources"
    job = Path(seen.read_text().strip()).relative_to(cache).parts[0]
    assert list(cache.iterdir()) == []

    (cache / job / "unpacked_x").mkdir(parents=True)
    (cache / job / "unpacked_x" / "one.txt").write_text("left by a crash")
    old = time.time() - PatchExecutionEngine.STALE_SOURCE_COPY_SECONDS - 60
    os.utime(cache / job, (old, old))
    PatchExecutionEngine.sweep_stale_source_copies(cache)
    assert list(cache.iterdir()) == []


# ---------------------------------------------------------------- the result is compared with the listing

ODD_NAMES = {
    "音声/日本語.txt": b"1", "か\u3099.txt": b"22", " outer spaces ": b"333", "back\\slash.txt": b"4444",
    "col:on?.txt": b"55555", "line\nfeed.txt": b"666666", "u\u2028x.txt": b"7777777", "empty.txt": b"",
    "tab\tand = sign.txt": b"88888888",
}


@needs_7z
def test_files_with_unusual_names_count_as_unpacked(tmp_path):
    game = make_game(tmp_path)
    data = archive_patch(tmp_path, "patch.7z")
    packed = tmp_path / "packed"
    for name, payload in ODD_NAMES.items():
        (packed / name).parent.mkdir(parents=True, exist_ok=True)
        (packed / name).write_bytes(payload)
    subprocess.run(["7z", "a", str(in_patch(data, "patch.7z")), "."], cwd=packed, check=True, capture_output=True)

    assert apply(tmp_path, game, data) is True
    assert {name: (game / name).read_bytes() for name in ODD_NAMES} == ODD_NAMES


@needs_7z
def test_a_listed_file_that_was_not_unpacked_stops_the_patch(tmp_path, tools):
    real = shutil.which("7z")
    game = make_game(tmp_path)
    before = snapshot(game)
    data = archive_patch(tmp_path, "patch.7z")
    for name in ("a.txt", "b.txt"):
        (tmp_path / name).write_text(name * 3)
    subprocess.run([real, "a", str(in_patch(data, "patch.7z")), "a.txt", "b.txt"], cwd=tmp_path, check=True,
                   capture_output=True)
    # This 7z leaves b.txt out and still reports success.
    tools("7z", f'case "$1" in x) exec "{real}" "$@" -x!b.txt;; *) exec "{real}" "$@";; esac')

    with pytest.raises(PatchExtractionError, match=r"did not unpack every file of patch\.7z\. Missing: b\.txt"):
        apply(tmp_path, game, data)
    assert snapshot(game) == before


@needs_7z
def test_folders_of_a_7z_made_on_windows_are_not_missing_files(tmp_path):
    game = make_game(tmp_path)
    data = archive_patch(tmp_path, "patch.7z")
    in_patch(data, "patch.7z").write_bytes(WINDOWS_7Z)

    apply(tmp_path, game, data)
    assert (game / "Extra" / "Archive" / "script.dat").read_bytes() == b"new script"
    assert (game / "Extra" / "marker.txt").read_bytes() == b""


@needs_7z
@pytest.mark.parametrize("left_out", ["Extra/Archive/script.dat", "Extra/marker.txt"])
def test_a_file_missing_from_a_7z_made_on_windows_is_refused(tmp_path, tools, left_out):
    real = shutil.which("7z")
    game = make_game(tmp_path)
    before = snapshot(game)
    data = archive_patch(tmp_path, "patch.7z")
    in_patch(data, "patch.7z").write_bytes(WINDOWS_7Z)
    tools("7z", f'case "$1" in x) exec "{real}" "$@" "-x!{left_out}";; *) exec "{real}" "$@";; esac')

    with pytest.raises(PatchExtractionError, match=rf"Missing: {left_out}\.") as error:
        apply(tmp_path, game, data)
    assert "Missing: Extra," not in str(error.value)
    assert snapshot(game) == before


@pytest.mark.parametrize(
    "attributes, size, folder",
    [
        ("D", "0", True),
        ("DA", "0", True),
        ("RHD", "", True),
        ("D_ drwxr-xr-x", "0", True),
        ("A", "0", False),
        ("A -rw-r--r--", "0", False),
        ("00D00000", "0", False),  # unknown attributes, as a number
        ("D", "5", False),  # a folder has no contents
        ("", "0", False),
    ],
)
def test_windows_attributes_tell_a_folder_from_a_file(attributes, size, folder):
    record = {"Path": "Extra", "Size": size, "Attributes": attributes}
    assert PatchExecutionEngine._record_is_directory(record) is folder


def test_extra_streams_of_ntfs_files_are_not_expected_on_disk(tmp_path):
    (tmp_path / "out").mkdir()
    (tmp_path / "out" / "a.txt").write_bytes(b"abc")
    records = PatchExecutionEngine._parse_7z_records(
        "Path = a.txt\nSize = 3\nAlternate Stream = -\n\n"
        "Path = a.txt:Zone.Identifier\nSize = 26\nAlternate Stream = +\n"
    )
    PatchExecutionEngine._require_listed_files(records, tmp_path / "patch.rar", tmp_path / "out")


# ---------------------------------------------------------------- passwords


def assert_asks_for_no_password(tmp_path: Path, data: dict, name: str) -> None:
    game = make_game(tmp_path)
    before = snapshot(game)
    with pytest.raises(PatchExtractionError) as caught:
        apply(tmp_path, game, data)
    assert str(caught.value).startswith(f"{name} needs a password, and Furokuya cannot enter one.")
    assert snapshot(game) == before


@needs_7z
@pytest.mark.parametrize("name, options", [
    ("patch.7z", []), ("patch.7z", ["-mhe=on"]), ("patch.zip", []), ("patch.zip", ["-mem=AES256"]),
])
def test_an_archive_with_a_password_is_refused_with_a_clear_message(tmp_path, name, options):
    data = archive_patch(tmp_path, name)
    (tmp_path / "script.txt").write_text("translated")
    subprocess.run(["7z", "a", "-pplaceholder", *options, str(in_patch(data, name)), "script.txt"], cwd=tmp_path,
                   check=True, capture_output=True)
    assert_asks_for_no_password(tmp_path, data, name)


def test_an_inno_installer_with_a_password_is_refused_although_innoextract_only_warns(tmp_path, tools):
    tools("innoextract", 'echo 1 > "$3/readme.txt"\n'
                         'echo "Setup contains encrypted files, use the --password option to extract them" >&2\n')
    data = make_patch(tmp_path, {"setup.exe": b"MZ"}, [
        {"type": "extract_inno_setup", "source": "setup.exe", "destination": "{game_dir}/"},
    ])
    assert_asks_for_no_password(tmp_path, data, "setup.exe")


def test_the_tools_get_no_input(tmp_path, tools):
    seen = tmp_path / "seen"
    note = f'readlink /proc/$$/fd/0 >> "{seen}"\n'
    tools("7z", note + 'case "$1" in l) printf "Path = a.txt\\nSize = 0\\n";; x) : > "${3#-o}/a.txt";; esac\n')
    tools("innoextract", note + ': > "$3/b.txt"\n')
    data = make_patch(tmp_path, {"patch.7z": b"7z", "setup.exe": b"MZ"}, [
        {"type": "extract_archive", "source": "patch.7z", "destination": "{game_dir}/"},
        {"type": "extract_inno_setup", "source": "setup.exe", "destination": "{game_dir}/"},
    ])
    reader, writer = os.pipe()
    saved = os.dup(0)
    os.dup2(reader, 0)  # as in a terminal, where reading would wait for the user
    try:
        assert apply(tmp_path, make_game(tmp_path), data) is True
    finally:
        os.dup2(saved, 0)
        for fd in (reader, writer, saved):
            os.close(fd)
    assert seen.read_text().split() == ["/dev/null"] * 3


@needs_7z
def test_a_damaged_archive_stops_the_patch(tmp_path):
    data = archive_patch(tmp_path, "patch.7z")
    (tmp_path / "script.txt").write_text("translated " * 200)
    archive = in_patch(data, "patch.7z")
    subprocess.run(["7z", "a", "-mx=0", str(archive), "script.txt"], cwd=tmp_path, check=True, capture_output=True)
    archive.write_bytes(archive.read_bytes().replace(b"translated", b"TRANSLATED", 1))
    with pytest.raises(PatchExtractionError, match=r"7z could not unpack patch\.7z \(code 2\)"):
        apply(tmp_path, make_game(tmp_path), data)


# ---------------------------------------------------------------- size limits


@pytest.mark.parametrize("folder", ["", "app/"])
@pytest.mark.parametrize("limit, value", [("MAX_BOUND_FILES", 2), ("MAX_BOUND_BYTES", 11)])
def test_an_inno_installer_past_the_limits_is_not_installed(tmp_path, tools, monkeypatch, folder, limit, value):
    tools("innoextract", f'mkdir -p "$3/{folder}"\nfor n in 1 2 3; do printf 1234 > "$3/{folder}$n.txt"; done\n')
    monkeypatch.setattr(BackupManager, limit, value)
    game = make_game(tmp_path)
    before = snapshot(game)
    data = make_patch(tmp_path, {"setup.exe": b"MZ"}, [
        {"type": "extract_inno_setup", "source": "setup.exe", "destination": "{game_dir}/"},
    ])
    with pytest.raises(PatchExtractionError, match="over the limit"):
        apply(tmp_path, game, data)
    assert snapshot(game) == before
