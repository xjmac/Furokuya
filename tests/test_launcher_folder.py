"""``vnpm`` works on the files of the folder it is called in, and never runs a Python file from there."""

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from tests._installed import RealInstall

PYTHONS = sorted({sys.executable, *(path for name in ("python3.10", "python3.11") if (path := shutil.which(name)))})


@pytest.fixture
def folder(tmp_path):
    path = tmp_path / "my files"
    path.mkdir()
    return path


def test_file_names_on_the_command_line_belong_to_the_users_folder(tmp_path, folder):
    install = RealInstall(tmp_path)
    (folder / "raw.txt").write_text("nothing in here\n", encoding="utf-8")
    result = install.run("--export-licenses", "raw.txt", cwd=folder)
    # It read the file: it says that there are no ids in it, not that it is missing.
    assert result.returncode == 1 and "not found" not in result.stderr.lower(), result.stderr
    assert not list(install.dir.glob("*.txt"))


@pytest.mark.parametrize("python", PYTHONS)
def test_nothing_in_the_users_folder_is_imported(tmp_path, folder, python):
    install = RealInstall(tmp_path, python)
    for name in ("vnpatchmanager.py", "requests.py", "vdf.py", "json.py", "tkinter.py", "logging.py", "site.py"):
        (folder / name).write_text(f"open({str(tmp_path / 'ran')!r}, 'a').write({name!r})\n", encoding="utf-8")
    (folder / "vnpatchmanager").mkdir()
    (folder / "vnpatchmanager" / "__init__.py").write_text(f"open({str(tmp_path / 'ran')!r}, 'a')\n", encoding="utf-8")
    # The packages belong to the Python of this test run; another one stops at the first that does not fit.
    result = install.run("--version", cwd=folder)
    assert not (tmp_path / "ran").exists(), (tmp_path / "ran").read_text()
    if python == sys.executable:
        assert result.returncode == 0 and result.stdout.startswith("vnpm "), result.stderr


def test_a_folder_that_is_gone_is_no_problem(tmp_path, folder):
    install = RealInstall(tmp_path)
    gone = folder / "gone"
    gone.mkdir()
    command = f'rmdir "{gone}"; exec "{install.launcher}" --version'
    result = subprocess.run(["bash", "-c", command], cwd=gone, env=install.env(), capture_output=True, text=True, timeout=60)
    assert result.returncode == 0 and result.stdout.startswith("vnpm ")


def test_the_way_back_is_not_passed_on(monkeypatch, tmp_path):
    from vnpatchmanager import __main__ as entry

    monkeypatch.chdir(tmp_path)
    (tmp_path / "here").mkdir()
    monkeypatch.setenv("VNPM_START_DIR", str(tmp_path / "here"))
    entry._return_to_start_folder()
    assert Path.cwd() == tmp_path / "here" and "VNPM_START_DIR" not in os.environ
    entry._return_to_start_folder()
    assert Path.cwd() == tmp_path / "here"
