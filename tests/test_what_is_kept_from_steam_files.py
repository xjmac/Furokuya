"""What is read from Steam's files is kept: launch options until the file changes, a hero from the grid folder,
and the protontricks-launch command that was found.

Placeholders only: app id 900001, Steam user 10001, tmp_path.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest
import vdf

from furokuya import luna, steam_launch_options

APP_ID = "900001"


@pytest.fixture
def luna_share(tmp_path, monkeypatch):
    share = tmp_path / "furokuya-share"
    share.mkdir()
    monkeypatch.setenv("FUROKUYA_SHARE_DIR", str(share))
    return share


@pytest.fixture(autouse=True)
def _fresh_read_cache():
    steam_launch_options.forget_read_cache()
    yield
    steam_launch_options.forget_read_cache()


def _localconfig(user_dir: Path, options: str, app_id: str = APP_ID) -> Path:
    path = user_dir / "config" / "localconfig.vdf"
    path.parent.mkdir(parents=True, exist_ok=True)
    data = {"UserLocalConfigStore": {"Software": {"Valve": {"Steam": {"apps": {app_id: {"LaunchOptions": options}}}}}}}
    path.write_text(vdf.dumps(data, pretty=True), encoding="utf-8")
    return path


def _fake_luna_install(share: Path) -> None:
    exe = luna.luna_exe_path(share)
    exe.parent.mkdir(parents=True)
    exe.write_bytes(b"MZ")


def _stub(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    path.chmod(0o755)
    return path


# ---------------------------------------------------------------- game page


def test_hero_found_in_the_grid_folder_is_copied_without_manager_state(tmp_path):
    import io

    from PIL import Image

    from furokuya.cover_art_manager import CoverArtManager

    steam_root = tmp_path / "Steam"
    grid = steam_root / "userdata" / "10001" / "config" / "grid"
    grid.mkdir(parents=True)
    hero = io.BytesIO()
    Image.new("RGB", (192, 62), color="navy").save(hero, format="JPEG")
    (grid / f"{APP_ID}_hero.jpg").write_bytes(hero.getvalue())
    target = tmp_path / "covers" / f"{APP_ID}_hero.jpg"
    target.parent.mkdir()

    assert CoverArtManager.find_steam_library_hero(APP_ID, steam_root, target) is True
    assert target.read_bytes() == hero.getvalue()


# ---------------------------------------------------------- read cache


def test_launch_option_reads_parse_localconfig_only_after_it_changed(tmp_path, monkeypatch):
    steam_root = tmp_path / "Steam"
    wrapper = Path("/home/user/.local/share/furokuya/bin/luna-launch")
    cfg = _localconfig(steam_root / "userdata" / "10001", f'"{wrapper}" %command%')
    parses: list = []
    original = steam_launch_options._parse_localconfig
    monkeypatch.setattr(steam_launch_options, "_parse_localconfig", lambda raw: parses.append(1) or original(raw))

    read = steam_launch_options.read_luna_launch_option
    assert read(APP_ID, wrapper_path=wrapper, steam_root=steam_root) is True
    assert read(APP_ID, wrapper_path=wrapper, steam_root=steam_root) is True
    assert len(parses) == 1

    # Steam (or Furokuya) rewrote the file: it is parsed again.
    assert _localconfig(steam_root / "userdata" / "10001", "%command% -windowed") == cfg
    assert read(APP_ID, wrapper_path=wrapper, steam_root=steam_root) is False
    assert len(parses) == 2


# -------------------------------------------------- stored protontricks


def test_found_protontricks_is_stored_and_used_by_the_wrapper(luna_share, tmp_path, monkeypatch):
    home = tmp_path / "home" / "user"
    home.mkdir(parents=True)
    custom = tmp_path / "custom-bin"
    record = tmp_path / "started.txt"
    tool = _stub(custom / "protontricks-launch", f'#!/bin/sh\necho "$*" > "{record}"\n')
    monkeypatch.setenv("HOME", str(home))
    # Only the window's PATH has the custom folder.
    monkeypatch.setenv("PATH", str(custom))
    monkeypatch.setattr(luna, "FLATPAK_SYSTEM_DIRS", (tmp_path / "var-lib-flatpak",))

    found = luna.remember_protontricks_command()
    assert found == ("PATH", [str(tool)])
    assert luna.protontricks_store_path().read_text(encoding="utf-8") == f"{tool}\n"
    assert luna.stored_protontricks_command() == [str(tool)]
    written = luna.protontricks_store_path().stat().st_mtime_ns, luna.protontricks_store_path().stat().st_ino
    assert luna.remember_protontricks_command() == found  # the same again is not written again
    assert (luna.protontricks_store_path().stat().st_mtime_ns, luna.protontricks_store_path().stat().st_ino) == written

    # Steam starts the wrapper with a PATH that lacks the custom folder.
    result = _run_wrapper(tmp_path, home, luna_share)
    assert result.returncode == 0, result.stderr
    assert record.read_text(encoding="utf-8").startswith(f"--appid {APP_ID} ")


def _run_wrapper(tmp_path: Path, home: Path, share: Path):
    """Run luna-launch the way Steam does, with a PATH holding only basic tools."""
    path_dir = tmp_path / "steam-path"
    if not path_dir.exists():
        path_dir.mkdir()
        for name in ("bash", "cat", "date", "dirname", "env", "kill", "mkdir", "pgrep", "pkill", "sleep", "basename", "sh"):
            real = shutil.which(name, path=os.defpath + ":/usr/bin:/bin")
            if real:
                os.symlink(real, path_dir / name)
    if not luna.luna_exe_path(share).exists():
        _fake_luna_install(share)
    wrapper = luna.write_wrapper(share)
    game = _stub(tmp_path / "game", "#!/bin/sh\nsleep 2\n")
    env = {
        "PATH": str(path_dir),
        "HOME": str(home),
        "LUNA_DELAY": "0",
        "LUNA_EXE": str(luna.luna_exe_path(share)),
        "FUROKUYA_SHARE_DIR": str(share),
        "STEAM_COMPAT_DATA_PATH": str(tmp_path / "compat" / APP_ID),
        "XDG_CACHE_HOME": str(tmp_path / "cache"),
    }
    return subprocess.run(["bash", str(wrapper), str(game)], env=env, capture_output=True, text=True, timeout=30)


def test_stored_protontricks_that_is_gone_falls_back_to_a_runtime_lookup(luna_share, tmp_path, monkeypatch):
    home = tmp_path / "home" / "user"
    home.mkdir(parents=True)
    path_dir = tmp_path / "pathbin"
    path_dir.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("PATH", str(path_dir))
    monkeypatch.setattr(luna, "FLATPAK_SYSTEM_DIRS", (tmp_path / "var-lib-flatpak",))
    gone = tmp_path / "removed-bin" / "protontricks-launch"
    luna.protontricks_store_path().write_text(f"{gone}\n", encoding="utf-8")

    assert luna.stored_protontricks_command() is None
    assert luna.protontricks_launch_command() is None
    record = tmp_path / "started.txt"
    local = _stub(home / ".local" / "bin" / "protontricks-launch", f'#!/bin/sh\necho "$*" > "{record}"\n')
    assert luna.protontricks_launch_command() == ("~/.local/bin", [str(local)])

    # The wrapper skips the stored program that is gone and looks it up itself.
    result = _run_wrapper(tmp_path, home, luna_share)
    assert result.returncode == 0, result.stderr
    assert record.read_text(encoding="utf-8").startswith(f"--appid {APP_ID} ")

    luna.remember_protontricks_command()
    assert luna.stored_protontricks_command() == [str(local)]
