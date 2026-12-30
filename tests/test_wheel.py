"""What ``pip install`` puts on the computer has the files Furokuya reads at run time."""

import json
import os
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
BUILD = "import sys; from setuptools import build_meta; print(getattr(build_meta, 'build_' + sys.argv[1])(sys.argv[2]))"


def _build(kind: str, source: Path, target: Path) -> Path:
    """Build with the setuptools that is here. That needs no network, unlike ``pip wheel``."""
    target.mkdir()
    done = subprocess.run(
        [sys.executable, "-c", BUILD, kind, str(target)], cwd=source, capture_output=True, text=True, timeout=120
    )
    assert done.returncode == 0, done.stderr
    return target / done.stdout.split()[-1]


@pytest.fixture(scope="module")
def wheels(tmp_path_factory):
    """One wheel made from the repository, one from the source archive, as ``python -m build`` does it."""
    pytest.importorskip("setuptools", minversion="70.1", reason="the build tool is not installed")
    folder = tmp_path_factory.mktemp("wheel")
    source = folder / "source"
    source.mkdir()
    for name in ("pyproject.toml", "setup.py", "MANIFEST.in", "README.md", "LICENSE", "requirements.txt",
                 "vndb_steam_database.json"):
        shutil.copy(ROOT / name, source / name)
    for name in ("furokuya", "assets"):
        shutil.copytree(ROOT / name, source / name, ignore=shutil.ignore_patterns("__pycache__"))
    archive = _build("sdist", source, folder / "sdist")
    shutil.unpack_archive(archive, folder / "unpacked")
    (unpacked,) = (folder / "unpacked").iterdir()
    return {"repository": _build("wheel", source, folder / "a"), "source archive": _build("wheel", unpacked, folder / "b")}


@pytest.mark.parametrize("made_from", ["repository", "source archive"])
def test_the_wheel_has_every_module_and_the_files_furokuya_reads(wheels, made_from):
    with zipfile.ZipFile(wheels[made_from]) as wheel:
        names = {name for name in wheel.namelist() if ".dist-info/" not in name}
        modules = {str(path.relative_to(ROOT)) for path in (ROOT / "furokuya").rglob("*.py")}
        assert names == modules | {
            "furokuya/requirements-lock.txt",
            "furokuya/VNDB-LICENSE.md",
            "furokuya/vndb_steam_database.json",
            "furokuya/assets/app_icon.png",
            "furokuya/gui/fonts/ZenKakuGothicNew-Medium.ttf",
            "furokuya/gui/fonts/ZenKakuGothicNew-Bold.ttf",
            "furokuya/gui/fonts/OFL.txt",
            "furokuya/gui/pictures/logo.png",
        } | {str(path.relative_to(ROOT)) for path in (ROOT / "furokuya/gui/pictures/furoko").iterdir()}
        for name, original in (
            ("requirements-lock.txt", "furokuya/requirements-lock.txt"),
            ("vndb_steam_database.json", "vndb_steam_database.json"),
            ("assets/app_icon.png", "assets/app_icon.png"),
        ):
            assert wheel.read(f"furokuya/{name}") == (ROOT / original).read_bytes()


def test_an_installed_wheel_knows_the_offline_games(wheels, tmp_path):
    installed = tmp_path / "site-packages"
    with zipfile.ZipFile(wheels["source archive"]) as wheel:
        wheel.extractall(installed)
    code = (
        "import json, furokuya\n"
        "from furokuya.vndb_scanner import VNDBScanner\n"
        "print(json.dumps([furokuya.__file__, str(VNDBScanner.find_database_file()), len(VNDBScanner().bundled_db)]))\n"
    )
    done = subprocess.run(
        [sys.executable, "-c", code], cwd=tmp_path, env={**os.environ, "PYTHONPATH": str(installed), "HOME": str(tmp_path)},
        capture_output=True, text=True, timeout=60,
    )
    assert done.returncode == 0, done.stderr
    package, database, games = json.loads(done.stdout)
    assert package == str(installed / "furokuya" / "__init__.py")
    assert database == str(installed / "furokuya" / "vndb_steam_database.json")
    assert games == len(json.loads((ROOT / "vndb_steam_database.json").read_text(encoding="utf-8")))
