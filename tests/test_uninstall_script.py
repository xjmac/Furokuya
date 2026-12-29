"""Runs the real uninstall.sh against a small install in a temporary home folder.

systemctl and curl are stubs, Steam is a script named steam.sh whose pid is in
Steam's own pid file. Every run uses a HOME under tmp_path.
"""

import os
import pty
import select
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest
import vdf

from furokuya import game_starter, luna, steam_paths
from furokuya.shortcuts_vdf import load_shortcuts_vdf

REPO = Path(__file__).resolve().parent.parent
SCRIPT = REPO / "uninstall.sh"
APP = "900001"
OTHER_SHORTCUT = {"AppName": "Sample VN", "Exe": '"/home/user/vn/game.exe"'}


class Machine:
    def __init__(self, tmp_path: Path):
        self.home = tmp_path / "home dir"
        self.install = self.home / ".local" / "share" / "furokuya"
        self.launcher = self.install / "bin" / "furokuya"
        self.wrapper = self.install / "bin" / "luna-launch"
        self.cli = self.home / ".local" / "bin" / "furokuya"
        self.config = self.home / ".config" / "furokuya" / "config.json"
        self.native = self.home / ".local" / "share" / "Steam"
        self.flatpak = self.home / steam_paths.FLATPAK_APP / ".local" / "share" / "Steam"
        self.tools = tmp_path / "tools"
        self.calls = tmp_path / "calls.log"
        self.steam = None
        self.tools.mkdir()
        for tool in ("systemctl", "curl"):
            self._script(self.tools / tool, f'#!/bin/sh\necho "{tool} $*" >> "{self.calls}"\n')

        shutil.copytree(REPO / "scripts", self.install / "scripts")
        shutil.copytree(
            REPO / "furokuya", self.install / "furokuya", ignore=shutil.ignore_patterns("__pycache__")
        )
        self._script(self.install / "venv" / "bin" / "python3", f'#!/bin/sh\nexec "{sys.executable}" "$@"\n')
        self._script(self.launcher, "#!/bin/sh\nexit 0\n")
        self.cli.parent.mkdir(parents=True)
        self.cli.symlink_to(self.launcher)
        for path in (self.home / ".local/share/applications/furokuya.desktop", self.home / "Desktop/furokuya.desktop", self.config):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("furokuya", encoding="utf-8")

    @staticmethod
    def _script(path: Path, text: str) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        path.chmod(0o755)

    def add_luna(self) -> None:
        luna.write_wrapper(self.install)
        app = self.install / "lunatranslator" / "LunaTranslator_x64"
        for name in ("LunaTranslator.exe", "files/plugin.dll", "userconfig/config.json", "cache/history.db",
                     "cache/temp/x", "cache/update/new.zip", "cache/update_old/y"):
            (app / name).parent.mkdir(parents=True, exist_ok=True)
            (app / name).write_text(name, encoding="utf-8")

    def add_profile(self, account: str, options: str = "", root=None, exe=None) -> Path:
        config = (root or self.native) / "userdata" / account / "config"
        config.mkdir(parents=True)
        data = {"UserLocalConfigStore": {"Software": {"Valve": {"Steam": {"apps": {APP: {"LaunchOptions": options}}}}}}}
        (config / "localconfig.vdf").write_text(vdf.dumps(data, pretty=True), encoding="utf-8")
        own = {"AppName": "Furokuya", "Exe": exe or f'"{self.launcher}"'}
        (config / "shortcuts.vdf").write_bytes(vdf.binary_dumps({"shortcuts": {"0": OTHER_SHORTCUT, "1": own}}))
        return config

    def start_steam(self) -> None:
        script = self.tools / "steam.sh"
        os.mkfifo(self.tools / "never")
        self._script(script, f'#!/bin/bash\nread -r _ < "{self.tools}/never"\n')  # waits without using the CPU
        self.steam = subprocess.Popen(["bash", str(script)], stdin=subprocess.DEVNULL)
        pid_file = self.home / ".steam" / "steam.pid"
        pid_file.parent.mkdir(exist_ok=True)
        pid_file.write_text(f"{self.steam.pid}\n", encoding="utf-8")

    def stop_steam(self) -> None:
        if self.steam is not None:
            self.steam.kill()
            self.steam.wait()

    def env(self, **extra) -> dict:
        assert self.home.is_dir()
        return {"HOME": str(self.home), "PATH": f"{self.tools}:/usr/bin:/bin", "LC_ALL": "C.UTF-8", **extra}

    def run(self, *args: str, script: bytes = b"", **env) -> subprocess.CompletedProcess:
        """uninstall.sh read from a pipe, the way ``curl ... | bash`` runs it."""
        result = subprocess.run(
            ["bash", "-s", "--", *args], input=script or SCRIPT.read_bytes(),
            env=self.env(**env), cwd=self.tools, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=60,
        )
        result.stdout = result.stdout.decode("utf-8")
        return result

    def snapshot(self) -> dict:
        return {
            str(path.relative_to(self.home)): os.readlink(path) if path.is_symlink() else path.read_bytes()
            for path in sorted(self.home.rglob("*"))
            if (path.is_symlink() or path.is_file()) and path.name != "shortcuts-vdf.lock"
        }

    def options(self, config: Path) -> str:
        data = vdf.loads((config / "localconfig.vdf").read_text(encoding="utf-8"))
        return data["UserLocalConfigStore"]["Software"]["Valve"]["Steam"]["apps"][APP]["LaunchOptions"]

    def installed_files(self) -> list:
        return sorted(str(p.relative_to(self.install)) for p in self.install.rglob("*") if not p.is_dir())

    def option(self, rest: str = "%command%") -> str:
        return f'"{self.wrapper}" {rest}'

    def assert_game_starts(self) -> None:
        """What Steam runs for an option that still names the wrapper."""
        result = subprocess.run(["bash", "-c", f'"{self.wrapper}" sh -c "exit 7"'], env=self.env())
        assert result.returncode == 7


@pytest.fixture
def machine(tmp_path):
    made = Machine(tmp_path)
    yield made
    made.stop_steam()
    for path in tmp_path.rglob("*"):  # let pytest clean up read-only folders
        if path.is_dir() and not path.is_symlink():
            path.chmod(0o755)


def _shortcuts(config: Path) -> list:
    return list(load_shortcuts_vdf(config / "shortcuts.vdf")["shortcuts"].values())


# ------------------------------------------------------------------ success


def test_uninstall_cleans_every_profile_and_leaves_a_working_stub(machine):
    machine.add_luna()
    first = machine.add_profile("10001", machine.option("%command% -a"))
    second = machine.add_profile("10002", machine.option())
    flatpak = machine.add_profile("10003", machine.option(), root=machine.flatpak)

    result = machine.run()

    assert result.returncode == 0, result.stdout
    assert [machine.options(c) for c in (first, second, flatpak)] == ["%command% -a", "", ""]
    assert [_shortcuts(c) for c in (first, second, flatpak)] == [[OTHER_SHORTCUT]] * 3
    app = "lunatranslator/LunaTranslator_x64"
    assert machine.installed_files() == ["bin/luna-launch", f"{app}/cache/history.db", f"{app}/userconfig/config.json"]
    assert machine.wrapper.read_text(encoding="utf-8") == luna.PASSTHROUGH_SCRIPT
    machine.assert_game_starts()
    assert not os.path.lexists(machine.cli)
    assert not list(machine.home.rglob("furokuya.desktop"))
    assert machine.config.is_file()
    for place in (machine.wrapper, machine.install / app / "userconfig", machine.install / app / "cache"):
        assert str(place) in result.stdout
    assert machine.calls.read_text(encoding="utf-8").splitlines() == [
        "systemctl --user disable --now furokuya.service", "systemctl --user daemon-reload"
    ]


def test_the_font_goes_and_other_fonts_stay(machine):
    fonts = machine.home / ".fonts"
    fonts.mkdir()
    for name in ("furokuya-ZenKakuGothicNew-Bold.ttf", "furokuya-ZenKakuGothicNew-Medium.ttf", "ZenKakuGothicNew-Bold.ttf"):
        (fonts / name).write_text("font", encoding="utf-8")
    assert machine.run().returncode == 0
    assert [path.name for path in fonts.iterdir()] == ["ZenKakuGothicNew-Bold.ttf"]


def test_purge_also_deletes_luna_settings_and_config(machine):
    machine.add_luna()
    machine.add_profile("10001", machine.option())
    result = machine.run("--purge")
    assert result.returncode == 0, result.stdout
    assert machine.installed_files() == ["bin/luna-launch"]
    assert not machine.config.parent.exists()


def test_the_starter_goes_from_the_launch_options_and_leaves_a_stub(machine):
    starter = game_starter.path(machine.install)
    game_starter.ensure(machine.install)
    game_starter.change(APP, game_starter.JAPANESE, machine.install)
    cleared = machine.add_profile("10001", f'gamemoderun "{starter}" %command% -a')
    kept = machine.add_profile("10002", f'bash "{starter}" %command%')

    result = machine.run()

    assert machine.options(cleared) == "gamemoderun %command% -a"
    assert machine.options(kept) == f'bash "{starter}" %command%' and "still name Furokuya's starter" in result.stdout
    assert machine.installed_files() == ["bin/furokuya-launch"]
    machine.wrapper = starter
    machine.assert_game_starts()


def test_without_luna_nothing_of_the_install_folder_stays(machine):
    machine.add_profile("10001")
    result = machine.run()
    assert result.returncode == 0, result.stdout
    assert not machine.install.exists()


def test_a_launcher_command_of_another_program_stays(machine):
    machine.cli.unlink()
    machine.cli.write_text("another program", encoding="utf-8")
    result = machine.run()
    assert result.returncode == 0
    assert machine.cli.read_text(encoding="utf-8") == "another program"
    assert f"{machine.cli}, which does not belong" in result.stdout


# ------------------------------------------------------------------ the daemon


def _add_daemon(machine: Machine, active: bool = True, on_stop: str = ":") -> Path:
    """A user unit, and a systemctl that notes for each call whether Steam still has Furokuya's shortcut."""
    unit = machine.home / ".config" / "systemd" / "user" / "furokuya.service"
    unit.parent.mkdir(parents=True)
    unit.write_text("[Unit]\n", encoding="utf-8")
    shortcuts = machine.native / "userdata" / "10001" / "config" / "shortcuts.vdf"
    Machine._script(machine.tools / "systemctl", f"""#!/bin/bash
grep -aq "Furokuya" "{shortcuts}" && there=before || there=after
echo "$there $*" >> "{machine.calls}"
case "$2" in
    is-active) {str(active).lower()} ;;
    stop) {on_stop} ;;
esac
""")
    return unit


def _calls(machine: Machine) -> list:
    return machine.calls.read_text(encoding="utf-8").splitlines()


STOPPED = ["before --user is-active --quiet furokuya.service", "before --user stop furokuya.service"]


@pytest.mark.parametrize("active", [True, False])
def test_the_daemon_is_stopped_before_steam_is_cleaned(machine, active):
    machine.add_profile("10001")
    unit = _add_daemon(machine, active)
    result = machine.run()
    assert result.returncode == 0, result.stdout
    assert _calls(machine) == [
        *STOPPED, "after --user disable --now furokuya.service", "after --user daemon-reload"
    ]
    assert result.stdout.count("Stopping the Furokuya daemon") == int(active)
    assert not unit.exists() and not machine.install.exists()


@pytest.mark.parametrize("active", [True, False])
def test_the_daemon_runs_again_when_the_uninstall_stops_early(machine, active):
    config = machine.add_profile("10001")
    unit = _add_daemon(machine, active)
    config.chmod(0o555)
    result = machine.run()
    assert result.returncode == 1 and "Nothing was deleted" in result.stdout
    assert _calls(machine) == STOPPED + ["before --user start furokuya.service"] * active
    assert unit.exists()


def test_steam_opened_while_the_daemon_finishes_its_job_changes_nothing(machine):
    machine.add_profile("10001")
    pid_file = machine.home / ".steam" / "steam.pid"
    machine.start_steam()
    pid = pid_file.read_text(encoding="utf-8").strip()
    pid_file.unlink()
    _add_daemon(machine, on_stop=f'echo {pid} > "{pid_file}"')
    before = machine.snapshot()
    result = machine.run()
    pid_file.unlink()
    assert result.returncode == 1 and "Steam is running" in result.stdout, result.stdout
    assert machine.snapshot() == before
    assert _calls(machine) == [*STOPPED, "before --user start furokuya.service"]


def test_the_daemon_runs_again_after_an_interrupted_uninstall(machine):
    machine.add_profile("10001")
    unit = _add_daemon(machine)

    def interrupt() -> None:
        for entry in Path("/proc").glob("[0-9]*"):
            try:
                command = (entry / "cmdline").read_bytes()
                home = (entry / "environ").read_bytes()
            except OSError:
                continue
            if command == f"bash\0{SCRIPT}\0".encode() and f"HOME={machine.home}\0".encode() in home:
                os.kill(int(entry.name), signal.SIGTERM)

    code, shown = _in_terminal(machine, ("[y/N]", interrupt, b""))
    assert code != 0 and "Starting the Furokuya daemon again" in shown
    assert _calls(machine)[-1] == "after --user start furokuya.service"
    assert unit.exists() and machine.launcher.exists()


# ------------------------------------------------------------------ stops before deleting anything


def test_steam_running_without_a_terminal_changes_nothing(machine):
    machine.add_luna()
    machine.add_profile("10001", machine.option())
    machine.start_steam()
    before = machine.snapshot()
    result = machine.run()
    assert result.returncode == 1
    assert "Steam is running" in result.stdout and "Nothing was deleted" in result.stdout
    assert machine.snapshot() == before
    assert not machine.calls.exists()


def test_steam_running_is_seen_without_the_helper(machine):
    shutil.rmtree(machine.install / "scripts")
    machine.start_steam()
    before = machine.snapshot()
    result = machine.run()
    assert result.returncode == 1 and "Steam is running" in result.stdout
    assert machine.snapshot() == before


def _in_terminal(machine: Machine, *steps) -> tuple:
    """Run uninstall.sh on a terminal. Steps are (text to wait for, action, answer)."""
    main, side = pty.openpty()
    process = subprocess.Popen(
        ["bash", str(SCRIPT)], env=machine.env(), cwd=machine.tools, stdin=side, stdout=side, stderr=side
    )
    os.close(side)
    shown = b""

    deadline = time.monotonic() + 20

    def read_more() -> bool:
        nonlocal shown
        ready, _, _ = select.select([main], [], [], max(0.0, deadline - time.monotonic()))
        assert ready, f"uninstall.sh is still waiting after: {shown.decode()}"
        try:
            data = os.read(main, 4096)
        except OSError:
            return False
        shown += data
        return bool(data)

    try:
        for text, action, answer in steps:
            while text.encode() not in shown:
                assert read_more(), shown.decode()
            shown = shown.split(text.encode(), 1)[1]
            action()
            os.write(main, answer)
        while read_more():
            pass
        return process.wait(timeout=30), shown.decode()
    finally:
        process.kill()
        process.wait()
        os.close(main)


def test_in_a_terminal_it_waits_for_steam_to_be_closed(machine):
    config = machine.add_profile("10001")
    machine.start_steam()
    code, shown = _in_terminal(
        machine,
        ("check again", lambda: None, b"\n"),  # Steam is still open: asked again
        ("check again", machine.stop_steam, b"\n"),
        ("[y/N]", lambda: None, b"n\n"),
    )
    assert code == 0, shown
    assert _shortcuts(config) == [OTHER_SHORTCUT]
    assert not machine.install.exists() and machine.config.is_file()


def test_in_a_terminal_the_user_can_stop(machine):
    machine.add_profile("10001")
    machine.start_steam()
    before = machine.snapshot()
    code, shown = _in_terminal(machine, ("check again", lambda: None, b"q\n"))
    assert code == 1 and "Nothing was deleted" in shown
    assert machine.snapshot() == before


@pytest.mark.parametrize("damage", ["vdf package missing", "helper missing", "steam file read-only", "exe with arguments"])
def test_a_shortcut_that_cannot_be_removed_keeps_the_launcher(machine, damage):
    exe = f'"{machine.launcher}" --list' if damage == "exe with arguments" else None
    config = machine.add_profile("10001", exe=exe)
    if damage == "vdf package missing":
        Machine._script(machine.install / "venv/bin/python3", "#!/bin/sh\nexit 1\n")
        Machine._script(machine.tools / "python3", "#!/bin/sh\nexit 1\n")
    elif damage == "helper missing":
        (machine.install / "scripts/add_to_steam.py").unlink()
    elif damage == "steam file read-only":
        config.chmod(0o555)
    before = machine.snapshot()
    result = machine.run()
    assert result.returncode == 1, result.stdout
    assert "Remove 'Furokuya' from your Steam library" in result.stdout
    assert "Nothing was deleted" in result.stdout
    assert machine.snapshot() == before


def test_a_stub_that_cannot_be_written_keeps_the_wrapper(machine):
    machine.add_luna()
    config = machine.add_profile("10001", f'bash "{machine.wrapper}" %command%')
    machine.wrapper.parent.chmod(0o555)
    result = machine.run()
    assert result.returncode == 1 and "Nothing was deleted" in result.stdout
    assert machine.wrapper.read_text(encoding="utf-8") == luna.WRAPPER_SCRIPT
    assert machine.launcher.exists() and str(machine.wrapper) in machine.options(config)


@pytest.mark.parametrize("args", [("--dry-run",), ("--purge", "extra"), ("--help",)])
def test_options_that_do_not_uninstall(machine, args):
    before = machine.snapshot()
    result = machine.run(*args)
    assert result.returncode == (0 if args == ("--help",) else 2)
    assert "Usage: ./uninstall.sh" in result.stdout
    assert machine.snapshot() == before


@pytest.mark.parametrize("home", ["", "/", "relative/home", "{home}/../home dir", "{home}/missing"])
def test_an_unusable_home_changes_nothing(machine, home):
    before = machine.snapshot()
    result = machine.run(HOME=home.format(home=machine.home))
    assert result.returncode == 1 and "HOME is not set" in result.stdout
    assert machine.snapshot() == before


def test_a_truncated_download_does_nothing(machine):
    machine.add_luna()
    machine.add_profile("10001", machine.option())
    before = machine.snapshot()
    script = SCRIPT.read_bytes().rstrip()
    line_ends = [index for index, byte in enumerate(script) if byte == ord("\n")]
    cuts = [*line_ends[::12], *range(line_ends[-1] - 3, len(script))]
    for cut in cuts:
        machine.run(script=script[:cut])
    assert machine.snapshot() == before
    assert not machine.calls.exists()


# ------------------------------------------------------------------ partial failure and rerun


def test_an_undeletable_file_does_not_stop_the_rest_and_a_rerun_finishes(machine):
    machine.add_luna()
    config = machine.add_profile("10001", machine.option())
    locked = machine.install / "assets"
    locked.mkdir()
    (locked / "icon.png").write_bytes(b"png")
    locked.chmod(0o555)

    result = machine.run()

    assert result.returncode == 1
    assert "icon.png" in result.stdout and "uninstalled successfully" not in result.stdout
    assert machine.options(config) == "" and _shortcuts(config) == [OTHER_SHORTCUT]
    machine.assert_game_starts()
    left = machine.installed_files()
    assert "assets/icon.png" in left and "bin/furokuya" not in left and not (machine.install / "furokuya").exists()
    assert not os.path.lexists(machine.cli) and not list(machine.home.rglob("furokuya.desktop"))

    locked.chmod(0o755)
    result = machine.run()
    assert result.returncode == 0, result.stdout
    assert not locked.exists()
    machine.assert_game_starts()


def test_a_rerun_repairs_a_wrapper_an_earlier_uninstall_deleted(machine):
    config = machine.add_profile("10001", machine.option(), exe='"/home/user/other/furokuya"')
    shutil.rmtree(machine.install)
    result = machine.run()
    machine.assert_game_starts()
    # The option cannot be edited any more, so this is not a clean success.
    assert result.returncode == 1 and "still name LunaTranslator's wrapper" in result.stdout
    assert machine.option() == machine.options(config)


def test_an_option_furokuya_does_not_edit_is_named_and_keeps_working(machine):
    machine.add_luna()
    config = machine.add_profile("10001", f'bash "{machine.wrapper}" %command%')
    result = machine.run()
    assert result.returncode == 1 and f"apps/{APP}/LaunchOptions" in result.stdout
    assert machine.options(config) == f'bash "{machine.wrapper}" %command%'
    machine.assert_game_starts()


# ------------------------------------------------------------------ links


@pytest.mark.parametrize("with_luna", [False, True])
def test_an_install_folder_that_is_a_link_is_not_emptied(machine, tmp_path, with_luna):
    real = tmp_path / "big disk" / "furokuya"
    if with_luna:
        machine.add_luna()
    config = machine.add_profile("10001", machine.option() if with_luna else "")
    real.parent.mkdir()
    machine.install.rename(real)
    machine.install.symlink_to(real)

    result = machine.run()

    assert result.returncode == 0, result.stdout
    assert f"Furokuya's files in {real}" in result.stdout
    assert (real / "furokuya" / "luna.py").is_file()
    assert _shortcuts(config) == [OTHER_SHORTCUT]
    assert machine.install.is_symlink() is with_luna
    if with_luna:
        machine.assert_game_starts()


def test_a_linked_install_folder_is_emptied_only_when_the_user_agrees(machine, tmp_path):
    real = tmp_path / "furokuya-real"
    machine.install.rename(real)
    machine.install.symlink_to(real)
    code, shown = _in_terminal(
        machine, ("cache too? [y/N]", lambda: None, b"n\n"), (f"Delete everything in {real}?", lambda: None, b"y\n")
    )
    assert code == 0, shown
    assert not real.exists() and not os.path.lexists(machine.install)


def test_linked_luna_settings_are_not_deleted_through_the_link(machine, tmp_path):
    machine.add_luna()
    real = tmp_path / "luna-real"
    (machine.install / "lunatranslator").rename(real)
    (machine.install / "lunatranslator").symlink_to(real)
    before = sorted(path.name for path in real.rglob("*"))
    assert machine.run().returncode == 0
    assert (machine.install / "lunatranslator").is_symlink()
    assert sorted(path.name for path in real.rglob("*")) == before
    result = machine.run("--purge")
    assert result.returncode == 0 and str(real) in result.stdout
    assert not os.path.lexists(machine.install / "lunatranslator")
    assert sorted(path.name for path in real.rglob("*")) == before
