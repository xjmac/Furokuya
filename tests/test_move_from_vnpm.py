"""An installation from when the app was called VNPM gets the new names once, and nothing of the user's is lost."""

import hashlib
import json
import os

import pytest
import vdf

from furokuya import luna
from scripts import move_from_vnpm

APP_ID = 3790899342
OLD_WRAPPER = '"{home}/.local/share/vnpm/bin/luna-launch" %command%'


class Old:
    def __init__(self, home):
        self.machine = move_from_vnpm.Machine(home)
        self.home = home
        self.steam = home / ".local" / "share" / "Steam"
        self.config = self.steam / "userdata" / "10001" / "config"
        self.game = self.steam / "steamapps" / "common" / "Sample VN"
        self.other = home / "Games" / "Other Tale"
        self.prefix = self.steam / "steamapps" / "compatdata" / "900001" / "pfx"
        self.option = OLD_WRAPPER.format(home=home)

    def write(self, path, text="x"):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def shortcuts(self):
        return list(vdf.binary_loads((self.config / "shortcuts.vdf").read_bytes())["shortcuts"].values())


@pytest.fixture
def old(tmp_path, monkeypatch):
    home = tmp_path / "home" / "user"
    home.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    monkeypatch.setattr(move_from_vnpm, "PROC_ROOT", tmp_path / "proc")
    monkeypatch.setattr(move_from_vnpm.shutil, "which", lambda name: None)
    monkeypatch.setattr(move_from_vnpm.steam_guard, "is_steam_running", lambda **kwargs: False)
    old = Old(home)
    share = old.machine.old_share
    old.write(share / "bin" / "vnpm")
    old.write(share / "vnpatchmanager" / "cli.py")
    old.write(share / "bin" / "luna-launch", "#!/usr/bin/env bash\n# luna-launch: wrapper. Written by VNPM\n")
    old.write(share / "lunatranslator" / "LunaTranslator_x64" / "LunaTranslator.exe")
    old.write(share / "steam-pending.json", json.dumps({"wrapper": f"{share}/bin/luna-launch"}))
    old.write(share / "notes.txt", "mine")
    old.write(home / ".config" / "vnpatchmanager" / "config.json",
              json.dumps({"local_path": "/mnt/data/vnpm", "luna": {"path": f"{share}/lunatranslator"}}))
    old.write(home / ".cache" / "vnpatchmanager" / "covers" / "900001.jpg")
    old.write(old.machine.unit)
    old.write(home / "Desktop" / "vnpm.desktop")
    (home / ".local" / "bin").mkdir()
    (home / ".local" / "bin" / "vnpm").symlink_to(share / "bin" / "vnpm")

    old.write(old.steam / "config" / "loginusers.vdf", '"users"\n{\n}\n')
    old.write(old.game / ".vnpm-moved-aside" / "2026" / "mine.txt", "mine")
    old.write(old.game / ".backup" / "manifest.json", "backup")
    old.write(old.game.with_name(".Sample VN.vnpm-old-kept-1") / "data.bin", "only copy")
    old.write(old.prefix / "user.reg.vnpm_bak", "registry")
    old.write(old.other / "bin" / "other.exe")
    old.write(old.other / ".vnpm-moved-aside" / "a.txt")
    entries = [
        {"appid": APP_ID - 2**32, "AppName": "VN Patch Manager", "Exe": f'"{share}/bin/vnpm"',
         "StartDir": f'"{share}/bin/"', "LaunchOptions": "MINE=1 %command%"},
        {"appid": 5, "AppName": "Other Tale", "Exe": f'"{old.other}/bin/other.exe"', "StartDir": f'"{old.other}/bin"',
         "LaunchOptions": old.option, "tags": {"0": "Visual Novel", "1": "VNPM"}},
    ]
    old.config.mkdir(parents=True)
    (old.config / "shortcuts.vdf").write_bytes(
        vdf.binary_dumps({"shortcuts": {str(index): entry for index, entry in enumerate(entries)}})
    )
    old.write(old.config / "localconfig.vdf", vdf.dumps({"apps": {"900001": {"LaunchOptions": old.option}}}))
    monkeypatch.setattr(move_from_vnpm, "OLD_ART", {hashlib.sha256(b"old art").hexdigest()})
    old.write(old.config / "grid" / f"{APP_ID}p.jpg", "old art")
    old.write(old.config / "grid" / f"{APP_ID}_hero.jpg", "picked by the user")
    return old


def test_everything_gets_its_new_name(old):
    home, share = old.home, old.machine.share
    assert move_from_vnpm.main(["--check"]) == 0
    assert move_from_vnpm.main(["--move"]) == 0

    left = [path for path in home.rglob("*") if "vnpm" in path.name or "vnpatch" in path.name]
    assert left == []
    settings = json.loads((home / ".config" / "furokuya" / "config.json").read_text())
    assert settings == {"local_path": "/mnt/data/vnpm", "luna": {"path": f"{share}/lunatranslator"}}
    assert (home / ".cache" / "furokuya" / "covers" / "900001.jpg").is_file()
    assert json.loads((share / "steam-pending.json").read_text()) == {"wrapper": f"{share}/bin/luna-launch"}
    assert (share / "notes.txt").read_text() == "mine"
    assert luna.luna_is_installed(share) and luna.wrapper_is_full(share)


def test_steam_starts_the_new_names_and_keeps_ids_and_picked_art(old):
    assert move_from_vnpm.main(["--move"]) == 0
    share = old.machine.share
    own, other = old.shortcuts()
    assert (own["appid"], own["AppName"], own["LaunchOptions"]) == (APP_ID - 2**32, "Furokuya", "MINE=1 %command%")
    assert (own["Exe"], own["StartDir"]) == (f'"{share}/bin/furokuya"', f'"{share}/bin/"')
    option = f'"{share}/bin/luna-launch" %command%'
    assert (other["appid"], other["LaunchOptions"], other["tags"]) == (5, option, {"0": "Visual Novel", "1": "Furokuya"})
    local = vdf.loads((old.config / "localconfig.vdf").read_text())
    assert local["apps"]["900001"]["LaunchOptions"] == option
    assert [path.name for path in (old.config / "grid").iterdir()] == [f"{APP_ID}_hero.jpg"]
    assert len(list(old.config.glob("*.vdf.furokuya-*.bak"))) == 2


def test_copies_in_and_beside_the_games_stay_and_backups_are_not_touched(old):
    assert move_from_vnpm.main(["--move"]) == 0
    assert (old.game / ".furokuya-moved-aside" / "2026" / "mine.txt").read_text() == "mine"
    assert (old.game.with_name(".Sample VN.furokuya-old-kept-1") / "data.bin").read_text() == "only copy"
    assert (old.game / ".backup" / "manifest.json").read_text() == "backup"
    assert (old.prefix / "user.reg.furokuya_bak").read_text() == "registry"
    assert (old.other / ".furokuya-moved-aside" / "a.txt").is_file()


@pytest.mark.parametrize("step", ["rename_game_files", "update_steam", "move_folders", "move_share", "delete_program"])
def test_a_move_that_was_cut_off_is_finished_by_the_next(old, monkeypatch, step):
    real = getattr(move_from_vnpm, step)

    def cut_off(machine):
        real(machine) if step != "delete_program" else None
        raise OSError("cut off")

    monkeypatch.setattr(move_from_vnpm, step, cut_off)
    assert move_from_vnpm.main(["--move"]) == 1
    assert old.machine.old_share.is_dir()
    monkeypatch.setattr(move_from_vnpm, step, real)
    test_everything_gets_its_new_name(old)


def test_what_is_there_already_is_never_replaced(old):
    new = old.write(old.home / ".config" / "furokuya" / "config.json", "new")
    assert move_from_vnpm.main(["--move"]) == 1
    assert new.read_text() == "new"
    assert (old.home / ".config" / "vnpatchmanager" / "config.json").is_file()


@pytest.mark.parametrize("open_app", ["steam", "window"])
def test_nothing_is_moved_while_steam_or_the_old_window_is_open(old, monkeypatch, capsys, open_app):
    if open_app == "steam":
        monkeypatch.setattr(move_from_vnpm.steam_guard, "is_steam_running", lambda **kwargs: True)
    else:
        process = move_from_vnpm.PROC_ROOT / "4242"
        process.mkdir(parents=True)
        python = old.machine.old_share / "venv" / "bin" / "python3"
        (process / "cmdline").write_bytes(b"\0".join([os.fsencode(python), b"-m", b"vnpatchmanager", b""]))
    assert move_from_vnpm.main(["--check"]) == 1
    assert ("Steam is running" if open_app == "steam" else "VNPM is open") in capsys.readouterr().out
    if open_app == "steam":  # opened after the check
        assert move_from_vnpm.main(["--move"]) == 1
        assert (old.home / ".config" / "vnpatchmanager" / "config.json").is_file()


def test_a_drive_that_is_away_does_not_hold_up_the_rest(old, monkeypatch, capsys):
    real = os.listdir

    def listdir(path):
        if str(path) == str(old.other):
            raise OSError(113, "No route to host")
        return real(path)

    monkeypatch.setattr(move_from_vnpm.os, "listdir", listdir)
    assert move_from_vnpm.main(["--move"]) == 0
    assert "No route to host" in capsys.readouterr().out


def test_without_an_old_installation_nothing_happens(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("HOME", str(tmp_path))
    assert move_from_vnpm.main(["--check"]) == move_from_vnpm.main(["--move"]) == 0
    assert capsys.readouterr().out == "" and list(tmp_path.iterdir()) == []
