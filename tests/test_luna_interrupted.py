"""LunaTranslator's settings and history survive an update or removal that fails or is killed (SIGKILL) at any step."""

import errno
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from tests._luna_copies import APP, OWN, app_dir, install, make_install, own_files, read, remove, replace_os_call, write
from furokuya import luna
from furokuya.exceptions import LunaError

REPO = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("action", ["install", "remove"])
@pytest.mark.parametrize("following", ["install", "remove", "uninstall+install"])
def test_settings_survive_a_kill_at_every_step(tmp_path, action, following):
    run = subprocess.run(
        [sys.executable, "-m", "tests._luna_crash_driver", str(tmp_path), action, following],
        cwd=REPO, env=os.environ.copy(), capture_output=True, text=True, timeout=300,
    )
    assert run.returncode == 0, run.stderr[-3000:]
    assert int(re.fullmatch(r"(\d+) steps", run.stdout.strip()).group(1)) > 10


@pytest.fixture
def share(tmp_path):
    return tmp_path / "share"


def _names(share: Path) -> list:
    return sorted(path.name for path in share.iterdir() if path.name.startswith("lunatranslator"))


@pytest.mark.parametrize("action", [install, remove])
def test_an_update_or_removal_keeps_settings_and_history_without_copying(share, action):
    app = make_install(share)
    model = (app / "cache/models/big.bin").stat().st_ino
    action(share)
    assert own_files(share) == OWN
    assert (app / "cache/models/big.bin").stat().st_ino == model
    assert _names(share) == ["lunatranslator"]


def test_a_reinstall_after_a_removal_has_the_history(share):
    make_install(share)
    remove(share)
    install(share)
    assert own_files(share) == OWN and luna.luna_is_installed(share)


def test_deleting_the_settings_deletes_every_copy_of_them(share):
    make_install(share)
    write(share, {"lunatranslator-userconfig.furokuya-keep/other.json": b"1", "lunatranslator-settings.furokuya-found/cache/a": b"2"})
    luna.remove_luna(share_dir=share, wipe_userconfig=True)
    assert _names(share) == []


# ------------------------------------------------------------------ failures


@pytest.mark.parametrize("failing", range(1, 5))
def test_a_failed_update_puts_everything_back(share, monkeypatch, failing):
    make_install(share)
    before = read(luna.luna_install_dir(share))
    real, calls = os.rename, []

    def rename(source, target, **kwargs):
        calls.append(target)
        if len(calls) == failing:
            raise OSError(errno.EIO, "Input/output error")
        return real(source, target, **kwargs)

    replace_os_call("rename", rename, set_attribute=monkeypatch.setattr)
    with pytest.raises(LunaError, match="Input/output error"):
        install(share)
    assert read(luna.luna_install_dir(share)) == before
    assert _names(share) == ["lunatranslator"]


def test_a_removal_that_fails_keeps_the_settings_and_can_be_repeated(share):
    app = make_install(share)
    (app / "files").chmod(0o555)
    try:
        with pytest.raises(OSError):
            remove(share)
        assert own_files(share).items() >= OWN.items()
    finally:
        (app / "files").chmod(0o755)
    remove(share)
    assert read(app) == OWN


# ------------------------------------------------------------------ what older versions left


KEEP = "lunatranslator-userconfig.furokuya-keep"
USERCONFIG = {name.split("/", 1)[1]: data for name, data in OWN.items() if name.startswith("userconfig")}


@pytest.mark.parametrize("action", [install, remove])
@pytest.mark.parametrize("live", [
    {},  # killed after everything was deleted
    {"userconfig/games/one.json": b"game settings"},  # ... while it was copied back
    {"userconfig/config.json": b'{"the'},  # ... in the middle of a file
    {"LunaTranslator.exe": b"MZ", "userconfig/config.json": b'{"theme": "dark"}'},  # ... while it was deleted
])
def test_a_removal_an_older_furokuya_did_not_finish(share, action, live):
    share.mkdir()
    write(app_dir(share), live)
    write(share / KEEP, USERCONFIG)
    result = action(share)
    assert {k: v for k, v in own_files(share).items() if k.startswith("userconfig")} == {
        f"userconfig/{name}": data for name, data in USERCONFIG.items()
    }
    assert _names(share) == ["lunatranslator"] and result["notes"] == []


@pytest.mark.parametrize("action", [install, remove])
def test_an_unfinished_copy_adds_nothing_to_the_settings_in_use(share, action):
    make_install(share)
    write(share / KEEP, {"config.json": b'{"theme": "dark"}'})
    action(share)
    assert own_files(share) == OWN and _names(share) == ["lunatranslator"]


@pytest.mark.parametrize("action", [install, remove])
def test_the_history_only_an_old_copy_has_comes_back(share, action):
    """An older update copied userconfig and was killed while it deleted the rest."""
    make_install(share)
    app = app_dir(share)
    old = share / "lunatranslator.furokuya-old" / APP
    old.mkdir(parents=True)
    (app / "cache").rename(old / "cache")
    action(share)
    assert own_files(share) == OWN and _names(share) == ["lunatranslator"]


@pytest.mark.parametrize("action", [install, remove])
def test_different_settings_are_both_kept_and_the_user_is_told(share, action):
    make_install(share)
    write(share / KEEP, {"config.json": b"other settings", "only-here.json": b"1"})
    write(share / "lunatranslator.furokuya-old" / APP, {
        "userconfig/config.json": b"even older", "cache/history.db": b"other history", "cache/history.db-wal": b"journal",
        "files/plugin.dll": b"x",
    })
    result = action(share)
    assert own_files(share) == {**OWN, "userconfig/only-here.json": b"1"}
    found, second = share / "lunatranslator-settings.furokuya-found", share / "lunatranslator-settings.furokuya-found-2"
    assert read(found) == {
        "userconfig/config.json": b"other settings",
        "cache/history.db": b"other history", "cache/history.db-wal": b"journal",
    }
    assert read(second) == {"userconfig/config.json": b"even older"}
    assert [str(folder) in note for folder, note in zip((found, second), result["notes"], strict=True)] == [True, True]


@pytest.mark.parametrize("action", [install, remove])
@pytest.mark.parametrize("link", ["lunatranslator", "lunatranslator/LunaTranslator_x64"])
def test_a_linked_install_is_left_alone(share, tmp_path, action, link):
    make_install(share)
    real = tmp_path / "big disk"
    (share / link).rename(real)
    (share / link).symlink_to(real)
    before = read(real)
    with pytest.raises(LunaError, match="is a link"):
        action(share)
    assert read(real) == before and (share / link).is_symlink()


def test_a_link_an_older_update_renamed_is_kept(share, tmp_path):
    make_install(share)
    write(tmp_path / "real", {"LunaTranslator_x64/userconfig/a": b"1"})
    (share / "lunatranslator.furokuya-old").symlink_to(tmp_path / "real")
    assert len(install(share)["notes"]) == 1
    assert (share / "lunatranslator-settings.furokuya-found" / "lunatranslator" / "LunaTranslator_x64/userconfig/a").read_bytes() == b"1"
