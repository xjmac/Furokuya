"""Messages about a failed patch name the file in the patch folder and what the tool said, and no private path."""

import errno
import os
import shutil
from pathlib import Path
from unittest.mock import patch

import pytest

from tests._games import apply, make_game, make_patch
from tests.test_apply_source_staging import _FakeShare, _smb_apply
from tests.test_proton_staging import _apply as proton_apply
from tests.test_proton_staging import _library
from vnpatchmanager import tool_output
from vnpatchmanager.exceptions import VNPatchError
from vnpatchmanager.patch_execution import PatchExecutionEngine


@pytest.fixture
def tools(tmp_path, monkeypatch):
    folder = tmp_path / "tools"
    folder.mkdir()
    monkeypatch.setenv("VNPM_TOOL_BIN", str(folder))

    def write(name: str, body: str) -> None:
        (folder / name).write_text("#!/bin/sh\n" + body, encoding="utf-8")
        (folder / name).chmod(0o755)

    return write


def failure(tmp_path: Path, action_type: str, source: str, files: dict | None = None) -> str:
    logs: list = []
    data = make_patch(tmp_path, files or {"files/setup.exe": b"MZ", "files/patch.7z": b"7z"}, [
        {"type": action_type, "source": source, "destination": "{game_dir}/"},
    ])
    with pytest.raises(VNPatchError) as caught:
        apply(tmp_path, make_game(tmp_path), data, logs)
    text = str(caught.value)
    assert str(tmp_path) not in text
    assert not any(str(tmp_path) in line for line in logs)
    return text


@pytest.mark.parametrize("action_type, expected", [
    ("copy_file", "Source file/folder does not exist: files/gone.dat"),
    ("extract_archive", "Archive file not found: files/gone.dat"),
])
def test_a_missing_file_is_named_as_in_the_patch_folder(tmp_path, action_type, expected):
    assert failure(tmp_path, action_type, "files\\gone.dat") == expected


def test_a_missing_installer_is_named_as_in_the_patch_folder(tmp_path):
    lib, game, _proton, src = _library(tmp_path, "exit 0\n")
    (src / "installer.exe").rename(src / "other.exe")
    with pytest.raises(VNPatchError) as caught:
        proton_apply(tmp_path, lib, game, src)
    assert "File not found at 'installer.exe'" in str(caught.value)
    assert str(tmp_path) not in str(caught.value)


def test_the_reason_of_innoextract_is_passed_on(tmp_path, tools):
    tools("innoextract", 'printf "Not a supported Inno Setup installer!\\nDone with 1 error.\\n" >&2; exit 2\n')
    assert failure(tmp_path, "extract_inno_setup", "files/setup.exe") == (
        "innoextract failed with code 2: Not a supported Inno Setup installer!"
    )


def test_the_reasons_of_7z_are_passed_on(tmp_path, tools):
    tools("7z", 'printf "\\nERROR: $4 : $4\\nOpen ERROR: Cannot open the file\\n\\nERRORS:\\nIs not archive\\n" >&2; exit 2\n')
    assert failure(tmp_path, "extract_archive", "files/patch.7z") == (
        "Failed to list archive patch.7z (code 2): Is not archive"
    )
    shutil.rmtree(tmp_path / "SampleVN")
    tools("7z", '[ "$1" = l ] && { printf "Path = a.txt\\nSize = 1\\n"; exit 0; }\n'
                'echo "Archives with Errors: 1"; echo "ERROR: Cannot create $4 : No space left on device" >&2; exit 2\n')
    assert failure(tmp_path, "extract_archive", "files/patch.7z") == (
        "7z could not unpack patch.7z (code 2): ERROR: Cannot create patch.7z : No space left on device"
    )


def test_the_reason_of_proton_is_passed_on(tmp_path):
    lib, game, _proton, src = _library(tmp_path, (
        'echo "wine: cannot find $2" >&2\n'
        'echo "0024:fixme:ole:something unimportant" >&2\n'
        "exit 53\n"
    ))
    with pytest.raises(VNPatchError) as caught:
        proton_apply(tmp_path, lib, game, src)
    assert str(caught.value) == "Proton executable failed with code 53: wine: cannot find installer.exe"


def test_a_file_that_cannot_be_copied_is_named_with_the_reason(tmp_path):
    def full(_src, dst, **_kwargs):
        raise OSError(errno.ENOSPC, "No space left on device", str(dst))

    with patch("vnpatchmanager.patch_execution.shutil.copy2", side_effect=full):
        text = failure(tmp_path, "copy_file", "files")
    assert text == "Could not copy files from the patch source: No space left on device"


def test_errors_of_an_smb_copy_are_short(tmp_path):
    share = _FakeShare(tmp_path / "share")
    (tmp_path / "share" / "data").mkdir(parents=True)

    def broken(src, dst, **_kwargs):
        raise shutil.Error([(src, dst, f"[Error 13] Access denied: '{dst}'"), (src, dst, "second")])

    share.copytree = broken
    with pytest.raises(VNPatchError) as caught:
        _smb_apply(tmp_path, share, make_game(tmp_path), [
            {"type": "copy_file", "source": "data", "destination": "{game_dir}/"},
        ])
    assert str(caught.value) == "Could not copy data from the patch source: [Error 13] Access denied: 'data'"


@pytest.mark.parametrize("text, expected", [
    ("cannot open /srv/someone/.cache/vnpm/a.7z", "cannot open a.7z"),
    ("'/srv/someone/My Games/x.txt' failed", "'My Games/x.txt' failed"),
    (r'failed to open L"Z:\\home\\PATH_USER\\setup.exe": c0000135', 'failed to open L"setup.exe": c0000135'),
    ("read and/or write error 1/2", "read and/or write error 1/2"),
])
def test_folders_are_left_out(text, expected):
    assert tool_output.without_paths(text) == expected


def test_a_reason_is_one_short_line():
    assert tool_output.reason("out\n", "") == "out"
    assert tool_output.reason("out", "\x1b[1;31mred\x1b[0m\n\n") == "red"
    assert tool_output.reason("", "") == ""
    assert len(tool_output.reason("", "x" * 5000)) == 200


def test_messages_about_unsafe_archives_name_no_folder(tmp_path):
    folder = tmp_path / "unpacked"
    folder.mkdir()
    (folder / "link").symlink_to(tmp_path / "secret")
    for check in (
        lambda: PatchExecutionEngine._validate_extracted_tree(folder),
        lambda: PatchExecutionEngine._reject_extract_escapes(folder, tmp_path / "cache", set()),
        lambda: PatchExecutionEngine._member_destination(folder, "link/a.txt", False),
    ):
        with pytest.raises(VNPatchError) as caught:
            check()
        assert str(tmp_path) not in str(caught.value)
        assert os.sep + "secret" not in str(caught.value)
