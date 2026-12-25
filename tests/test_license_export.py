"""``vnpm --export-licenses`` and scripts/convert_offline.py are one export, and it is private."""

import stat
from unittest.mock import patch

import pytest

from scripts import convert_offline
from vnpatchmanager import cli

OWNED = {
    "900001": {"name": "Sample VN"},
    "900002": {"name": "Steam App #900002"},
    "900003": {"name": "Another VN"},
    "900004": {"name": ""},
}


def _by_cli(dump, out):
    try:
        cli.main(["--export-licenses", str(dump), "--output-file", str(out)])
    except SystemExit as ended:
        return ended.code
    return 0


def _by_script(dump, out):
    return convert_offline.main(["--input", str(dump), "--output", str(out)])


@pytest.fixture(params=[_by_cli, _by_script])
def export(request, tmp_path):
    def run(text="AppID 900001, 900002, 900003, 900004, 900005", owned=OWNED, out=tmp_path / "names.txt"):
        dump = tmp_path / "dump.txt"
        if text is not None:
            dump.write_text(text)
        with patch("vnpatchmanager.steam_scanner.SteamScanner.get_owned_games", return_value=owned):
            return request.param(dump, out), out

    return run


def test_games_without_a_name_are_left_out_and_counted(export, capsys):
    code, out = export()
    assert code == 0
    assert out.read_text() == "Another VN\nSample VN\n"
    said = capsys.readouterr().out
    assert "Exported 2 games" in said and "Left out 2 AppIDs" in said
    assert "Sample VN" not in said


def test_only_the_owner_can_read_the_result(export, tmp_path):
    (tmp_path / "names.txt").write_text("old")
    (tmp_path / "names.txt").chmod(0o644)
    _code, out = export()
    assert stat.S_IMODE(out.stat().st_mode) == 0o600


def test_no_names_is_a_failure_and_keeps_the_old_file(export, tmp_path, capsys):
    (tmp_path / "names.txt").write_text("old")
    for owned in ({}, {"900002": OWNED["900002"]}):
        code, out = export(owned=owned)
        assert code == 1 and out.read_text() == "old"
        captured = capsys.readouterr()
        assert "no name for any of these games" in captured.err and "Success" not in captured.out


@pytest.mark.parametrize(("text", "message"), [(None, "not found"), ("no numbers", "Could not extract")])
def test_bad_input(export, capsys, text, message):
    assert export(text=text)[0] == 1
    assert message in capsys.readouterr().err


def test_a_folder_in_place_of_a_file(export, tmp_path, capsys):
    (tmp_path / "dump.txt").mkdir()
    assert export(text=None)[0] == 1
    assert "is a folder" in capsys.readouterr().err
    (tmp_path / "dump.txt").rmdir()
    assert export(out=tmp_path)[0] == 1
    assert "could not be written" in capsys.readouterr().err
    assert [p.name for p in tmp_path.iterdir()] == ["dump.txt"]
