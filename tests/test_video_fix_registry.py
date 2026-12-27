"""The video fix in user.reg: names in any case, no lost bytes, and a backup that is whole."""

import os
import shutil
from pathlib import Path

import pytest

from furokuya.codec_fixer import CodecFixer

HEADER = "WINE REGISTRY Version 2\n;; All keys relative to \\\\User\n\n"
SECTION = "[Software\\\\Wine\\\\DllOverrides] 1700000000\n"
FONTS = "\n[Software\\\\Wine\\\\Fonts] 1700000000\n\"quartz\"=\"not an override\"\n"
WANTED = CodecFixer.DLL_OVERRIDES


@pytest.fixture
def prefix(tmp_path, monkeypatch):
    folder = tmp_path / "pfx"
    folder.mkdir()
    monkeypatch.setattr(CodecFixer, "find_game_prefix", lambda _app_id: folder)
    return folder


def _fix(prefix: Path, text: str) -> str:
    (prefix / "user.reg").write_text(text, encoding="utf-8")
    ok, message = CodecFixer.apply_video_fixes("900001")
    assert ok, message
    return (prefix / "user.reg").read_text(encoding="utf-8")


def _entries(text: str) -> dict[str, str]:
    """What Wine reads: names in lower case, the last entry wins, of every section with the name."""
    found, inside = {}, False
    for line in text.splitlines():
        if line.startswith("["):
            inside = line.lower().startswith("[software\\\\wine\\\\dlloverrides]")
        elif inside and line.startswith('"'):
            name, value = line.split("=", 1)
            found[name.strip('"').lower()] = value.strip('"')
    return found


@pytest.mark.parametrize("section", ["[software\\\\wine\\\\dlloverrides]\n", SECTION.upper(), SECTION])
def test_a_section_in_another_case_is_the_same_section(prefix, section):
    after = _fix(prefix, HEADER + section + '"d3d11"="native"\n' + FONTS)
    assert after == HEADER + section + '"d3d11"="native"\n' + "".join(
        f'"{dll}"="{mode}"\n' for dll, mode in WANTED.items()
    ) + FONTS


def test_a_name_in_another_case_is_corrected_and_not_added_again(prefix):
    after = _fix(prefix, HEADER + SECTION + '"Quartz"="builtin"\n"MFPlay"="native,builtin"\n' + FONTS)
    assert '"Quartz"="native,builtin"\n"MFPlay"="native,builtin"\n' in after
    assert after.replace(FONTS, "").lower().count('"quartz"=') == 1
    assert after.lower().count('"mfplay"=') == 1
    assert after.endswith(FONTS)


def test_an_entry_for_a_full_path_is_corrected_too(prefix):
    after = _fix(prefix, HEADER + SECTION + '"*Quartz"="builtin"\n"*d3d9"="native"\n' + FONTS)
    assert _entries(after) == {**WANTED, "*quartz": "native,builtin", "*d3d9": "native"}
    assert '"*Quartz"="native,builtin"\n' in after


def test_a_section_an_older_version_added_beside_the_first_is_corrected(prefix):
    text = HEADER + "[software\\\\wine\\\\dlloverrides]\n\"wmp\"=\"native,builtin\"\n\n" + SECTION + '"WMP"="disabled"\n'
    assert _entries(_fix(prefix, text)) == WANTED


@pytest.mark.parametrize("text", [
    HEADER + SECTION + '"*wmp"="builtin"' + FONTS.replace("\n[", "\n\n["), HEADER.rstrip("\n"), HEADER + SECTION.rstrip("\n"), "",
])
def test_a_second_run_changes_nothing(prefix, text):
    first = _fix(prefix, text)
    assert _entries(first).items() >= WANTED.items()
    assert _fix(prefix, first) == first
    assert "No change" in CodecFixer.apply_video_fixes("900001")[1]


def test_bytes_that_are_not_utf8_and_line_ends_are_kept(prefix):
    before = b"WINE REGISTRY Version 2\r\n\r\n[Software\\\\Sample]\r\n\"Folder\"=\"\x83Q\x81[\x83\x80 \xc3\xa9\"\r\n"
    (prefix / "user.reg").write_bytes(before)
    ok, message = CodecFixer.apply_video_fixes("900001")
    assert ok, message
    assert (prefix / "user.reg").read_bytes().startswith(before)
    assert (prefix / "user.reg.furokuya_bak").read_bytes() == before


def test_a_backup_that_could_not_be_finished_is_not_kept(prefix, monkeypatch):
    before = HEADER + SECTION
    (prefix / "user.reg").write_text(before, encoding="utf-8")

    def _disk_full(*_args, **_kwargs):
        raise OSError(28, "No space left on device")

    def _half(_source, target, **_kwargs):
        Path(target).write_text(before[:10], encoding="utf-8")
        _disk_full()

    with monkeypatch.context() as broken:
        broken.setattr(shutil, "copy2", _half)
        broken.setattr(os, "fsync", _disk_full)
        ok, message = CodecFixer.apply_video_fixes("900001")
    assert ok is False
    assert "No space left" in message
    assert [path.name for path in prefix.iterdir() if path.name.startswith("user.reg")] == ["user.reg"]
    assert (prefix / "user.reg").read_text(encoding="utf-8") == before

    assert CodecFixer.apply_video_fixes("900001")[0] is True
    assert (prefix / "user.reg.furokuya_bak").read_text(encoding="utf-8") == before


def test_the_backup_has_the_mode_of_the_file(prefix):
    (prefix / "user.reg").write_text(HEADER, encoding="utf-8")
    (prefix / "user.reg").chmod(0o600)
    assert CodecFixer.apply_video_fixes("900001")[0] is True
    assert (prefix / "user.reg.furokuya_bak").stat().st_mode & 0o777 == 0o600
