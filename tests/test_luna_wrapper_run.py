"""Runs the real luna-launch wrapper: stopping it, one LunaTranslator per game, and what it says when it gives up.

Steam, protontricks and the game are small scripts in tmp_path. The programs of
the game's prefix are links to ``sleep`` with the prefix in their environment,
as Proton passes it.
"""

import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from furokuya import luna

APP_ID = "900001"


def _script(path: Path, body: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/bash\n" + body, encoding="utf-8")
    path.chmod(0o755)
    return path


def _wait_for(done, what: str, seconds: float = 15.0):
    end = time.monotonic() + seconds
    while not done():
        assert time.monotonic() < end, f"timed out: {what}"
        time.sleep(0.02)


class Deck:
    """A LunaTranslator install, a fake Steam and a fake protontricks that note what was started."""

    def __init__(self, tmp_path: Path):
        self.tmp = tmp_path
        self.share = tmp_path / "home" / ".local" / "share" / "furokuya"
        self.wrapper = luna.write_wrapper(self.share)
        exe = luna.luna_exe_path(self.share)
        exe.parent.mkdir(parents=True)
        exe.write_bytes(b"MZ")
        self.bin = tmp_path / "bin"
        self.bin.mkdir()
        for name in ("wineserver", "LunaTranslator.exe"):
            (self.bin / name).symlink_to(shutil.which("sleep"))
        self.prefix = tmp_path / "compatdata" / APP_ID
        self.prefix.mkdir(parents=True)
        self.events = tmp_path / "events"
        self.events.write_text("", encoding="utf-8")
        # LunaTranslator notes its pid and that it was closed. The wrapper ends its program
        # and sends it one or two signals, so none of them may end it before it wrote that.
        _script(self.bin / "protontricks-launch", f"""
trap 'stopped=1' TERM
echo "luna $$ $*" >> "{self.events}"
"{self.bin}/LunaTranslator.exe" 60 &
[[ -n "${{stopped:-}}" ]] || wait
kill $! 2>/dev/null
echo "closed luna" >> "{self.events}"
""")
        self.steam()
        self.processes: list = []

    def steam(self, body: str = "exit 0\n") -> None:
        _script(self.bin / "steam", f'echo "steam $$ $*" >> "{self.events}"\n{body}')

    def game(self, body: str) -> Path:
        return _script(self.tmp / "game", f'echo "game $$" >> "{self.events}"\n{body}')

    def env(self, **extra) -> dict:
        return {
            "PATH": f"{self.bin}:/usr/bin:/bin", "HOME": str(self.tmp / "home"), "LUNA_DELAY": "0",
            "XDG_CACHE_HOME": str(self.tmp / "cache"), "STEAM_COMPAT_DATA_PATH": str(self.prefix), **extra,
        }

    def start(self, *args, **env) -> subprocess.Popen:
        process = subprocess.Popen(
            [str(self.wrapper), *map(str, args)], env=self.env(**env), start_new_session=True,
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            # A test run in the background passes an ignored SIGINT on, which bash cannot trap.
            preexec_fn=lambda: signal.signal(signal.SIGINT, signal.SIG_DFL),
        )
        self.processes.append(process)
        return process

    def start_wineserver(self) -> subprocess.Popen:
        process = subprocess.Popen([str(self.bin / "wineserver"), "60"], env=self.env(WINEPREFIX=f"{self.prefix}/pfx"))
        self.processes.append(process)
        return process

    def lines(self, word: str) -> list:
        return [line for line in self.events.read_text(encoding="utf-8").splitlines() if line.startswith(word + " ")]

    def wait_for_line(self, word: str) -> str:
        _wait_for(lambda: self.lines(word), f"{word} in {self.events.read_text()!r}, log {self.log()!r}")
        return self.lines(word)[0]

    def log(self) -> str:
        log = self.tmp / "cache" / "luna-launch.log"
        return log.read_text(encoding="utf-8") if log.exists() else ""

    def clean_up(self) -> None:
        for process in self.processes:
            if process.poll() is None:
                process.kill()
            process.wait()
            if process.stdout:
                process.stdout.close()
        for entry in Path("/proc").glob("[0-9]*"):  # whatever a failed test left
            try:
                if str(self.tmp).encode() in (entry / "environ").read_bytes() and int(entry.name) != os.getpid():
                    os.kill(int(entry.name), signal.SIGKILL)
            except OSError:
                pass


@pytest.fixture
def deck(tmp_path):
    made = Deck(tmp_path)
    yield made
    made.clean_up()


def _alive(pid: int) -> bool:
    try:
        return Path(f"/proc/{pid}/stat").read_text(encoding="utf-8").rsplit(")", 1)[1].split()[0] not in "ZX"
    except OSError:
        return False


# ------------------------------------------------------------------ the data folder


@pytest.mark.parametrize("how", ["direct", "through a link"])
def test_the_wrapper_uses_the_folder_it_is_in(deck, tmp_path, how):
    program = deck.wrapper
    if how == "through a link":
        program = tmp_path / "my-link"
        program.symlink_to(deck.wrapper)
    env = deck.env(LUNA_DRY_RUN="1", XDG_DATA_HOME=str(tmp_path / "elsewhere"), HOME=str(tmp_path / "steam-home"))
    plan = subprocess.run([str(program), "game"], env=env, capture_output=True, text=True, timeout=20)
    assert f"--appid {APP_ID} {luna.luna_exe_path(deck.share)} " in plan.stdout


def test_furokuya_share_dir_still_wins(deck, tmp_path):
    env = deck.env(LUNA_DRY_RUN="1", FUROKUYA_SHARE_DIR=str(tmp_path / "chosen"))
    plan = subprocess.run([str(deck.wrapper), "game"], env=env, capture_output=True, text=True, timeout=20)
    assert f"{luna.luna_exe_path(tmp_path / 'chosen')} " in plan.stdout


# ------------------------------------------------------------------ the game's exit status


@pytest.mark.parametrize("status", [0, 7])
def test_the_wrapper_ends_with_the_status_of_the_game_and_closes_luna(deck, status):
    game = deck.game(f"while ! grep -q ^luna '{deck.events}'; do sleep 0.05; done\nexit {status}\n")
    assert deck.start(game).wait(20) == status
    luna_pid = int(deck.wait_for_line("luna").split()[1])
    _wait_for(lambda: not _alive(luna_pid), "LunaTranslator is still there")


def test_a_luna_that_left_its_start_command_is_closed_with_the_game(deck):
    """protontricks can end while LunaTranslator goes on. The wrapper's tag is then the only way to know it."""
    _script(deck.bin / "protontricks-launch", f"""
env -u STEAM_COMPAT_DATA_PATH setsid "{deck.bin}/LunaTranslator.exe" 60 >/dev/null 2>&1 &
echo "luna $!" >> "{deck.events}"
""")
    other = subprocess.Popen([str(deck.bin / "LunaTranslator.exe"), "60"], env=deck.env(STEAM_COMPAT_DATA_PATH=""))
    deck.processes.append(other)
    game = deck.game(f"while ! grep -q ^luna '{deck.events}'; do sleep 0.05; done\nsleep 0.3\n")
    assert deck.start(game).wait(20) == 0
    luna_pid = int(deck.wait_for_line("luna").split()[1])
    _wait_for(lambda: not _alive(luna_pid), "LunaTranslator is still there")
    assert other.poll() is None, "a LunaTranslator the wrapper did not start was closed"


def test_a_game_without_a_prefix_runs_without_luna(deck):
    game = deck.game("sleep 0.5\nexit 3\n")
    process = deck.start(game, STEAM_COMPAT_DATA_PATH="")
    assert process.wait(20) == 3
    assert deck.lines("luna") == [] and "no Proton prefix" in deck.log()


# ------------------------------------------------------------------ stopping it

# A game that saves before it ends. ``sleep & wait`` lets bash run the trap at once.
SAVES_ON_TERM = """
trap 'echo "asked to stop" >> "{events}"; sleep 0.5; echo "game saved" >> "{events}"; exit 5' TERM
echo "ready now" >> "{events}"
while :; do sleep 0.1 & wait $!; done
"""


@pytest.mark.parametrize("sent", [signal.SIGTERM, signal.SIGINT, signal.SIGHUP])
def test_a_signal_reaches_the_game_and_luna_is_closed_after_it(deck, sent):
    process = deck.start(deck.game(SAVES_ON_TERM.format(events=deck.events)))
    deck.wait_for_line("ready")
    luna_pid = int(deck.wait_for_line("luna").split()[1])
    # Until then bash runs small commands, and can miss a SIGINT that comes while it waits for one.
    _wait_for(lambda: "scheduled" in deck.log(), "LunaTranslator was not scheduled")
    process.send_signal(sent)
    deck.wait_for_line("asked")
    process.send_signal(sent)  # asking twice does not end the wrapper before the game
    assert process.wait(20) == 5
    _wait_for(lambda: not _alive(luna_pid), "LunaTranslator is still there")
    order = [line for line in deck.events.read_text(encoding="utf-8").splitlines() if line in ("game saved", "closed luna")]
    assert order == ["game saved", "closed luna"]


def test_a_wait_that_ends_too_early_does_not_end_the_wrapper_before_the_game(deck, tmp_path):
    # A second signal at the wrong moment makes bash's "wait" end once more, after its trap already ran.
    early = tmp_path / "early-wait"
    early.write_text(
        'if [[ "$0" == */luna-launch ]]; then\n'
        '    wait() { if [[ -z "${ended_early:-}" ]]; then ended_early=1; return 143; fi; builtin wait "$@"; }\n'
        "fi\n",
        encoding="utf-8",
    )
    game = deck.game(f"sleep 1\necho 'game saved' >> '{deck.events}'\nexit 5\n")
    assert deck.start(game, BASH_ENV=str(early)).wait(20) == 5
    assert "game saved" in deck.events.read_text(encoding="utf-8")


def test_a_process_that_ends_while_it_is_looked_at_does_not_hold_the_wrapper(deck, tmp_path):
    # Reading /proc/<pid>/cmdline or environ then fails, and "read" leaves its variable as it was.
    vanishing = tmp_path / "vanishing"
    vanishing.write_text(
        'if [[ "$0" == */luna-launch ]]; then\n'
        '    reads=0\n'
        '    read() { [[ "$2" != -d ]] || ((++reads == 1)) || return 1; builtin read "$@"; }\n'
        "fi\n",
        encoding="utf-8",
    )
    assert deck.start(deck.game("exit 5\n"), BASH_ENV=str(vanishing)).wait(20) == 5


def test_a_signal_before_luna_starts_also_stops_its_start(deck):
    game = deck.game(SAVES_ON_TERM.format(events=deck.events).replace("sleep 0.5", "sleep 2"))
    process = deck.start(game, LUNA_DELAY="1")
    deck.wait_for_line("ready")
    _wait_for(lambda: "scheduled" in deck.log(), "LunaTranslator was not scheduled")
    process.send_signal(signal.SIGTERM)
    assert process.wait(20) == 5
    time.sleep(0.3)
    assert deck.lines("luna") == []


def test_a_game_that_dies_of_the_signal_ends_the_wrapper_with_its_status(deck):
    process = deck.start(deck.game('exec sleep 60\n'))
    deck.wait_for_line("luna")
    process.send_signal(signal.SIGTERM)
    assert process.wait(20) == 128 + signal.SIGTERM


def test_stopping_the_buttons_wrapper_closes_luna_but_not_steam_or_the_game(deck):
    deck.steam("exec sleep 60\n")  # Steam was not running: the command becomes the client
    server = deck.start_wineserver()
    process = deck.start("--steam-appid", APP_ID)
    steam_pid = int(deck.wait_for_line("steam").split()[1])
    luna_pid = int(deck.wait_for_line("luna").split()[1])
    process.send_signal(signal.SIGTERM)
    process.wait(20)
    _wait_for(lambda: not _alive(luna_pid), "LunaTranslator is still there")
    assert _alive(steam_pid) and server.poll() is None


# ------------------------------------------------------------------ one LunaTranslator per game


def test_the_button_and_the_steam_option_start_one_luna(deck):
    # What Steam does for the button when the game also has the launch option.
    # It runs until both wrappers have seen it, however slow the computer is.
    game = deck.game(f"""
WINEPREFIX="{deck.prefix}/pfx" "{deck.bin}/wineserver" 60 &
until grep -q ^luna "{deck.events}" && grep -q "another luna-launch" "{deck.tmp}/cache/luna-launch.log"; do sleep 0.05; done
kill $!
""")
    deck.steam(f'"{deck.wrapper}" "{game}" &\nexit 0\n')
    button = deck.start("--steam-appid", APP_ID)
    assert button.wait(20) == 0
    deck.wait_for_line("luna")
    _wait_for(lambda: "game exited" in deck.log(), "the game did not end")
    assert len(deck.lines("luna")) == 1 and len(deck.lines("game")) == 1
    assert "another luna-launch" in deck.log()


def test_two_presses_of_the_button_start_one_luna(deck):
    first, second = deck.start("--steam-appid", APP_ID), deck.start("--steam-appid", APP_ID)
    _wait_for(lambda: len(deck.lines("steam")) == 2, "Steam was not asked twice")
    server = deck.start_wineserver()
    deck.wait_for_line("luna")
    _wait_for(lambda: "another luna-launch" in deck.log(), "both presses went on")
    server.terminate()
    assert {first.wait(20), second.wait(20)} == {0}
    assert len(deck.lines("luna")) == 1


def test_the_wrapper_of_another_game_does_not_count(deck, tmp_path):
    other = deck.start(deck.game("sleep 30\n"), STEAM_COMPAT_DATA_PATH=str(tmp_path / "compatdata" / "900002"))
    deck.wait_for_line("luna")
    server = deck.start_wineserver()
    button = deck.start("--steam-appid", APP_ID)
    _wait_for(lambda: len(deck.lines("luna")) == 2, "the button started no LunaTranslator")
    server.terminate()
    assert button.wait(20) == 0
    assert [line.split()[3] for line in deck.lines("luna")] == ["900002", "900001"]
    assert other.poll() is None


# ------------------------------------------------------------------ waiting for the game, and giving up


def _steam_runs(deck, runs: bool) -> None:
    """Whether the wrapper sees a Steam client. A real one on this computer must not count."""
    _script(deck.bin / "pgrep", f'case "$*" in *steam*) exit {int(not runs)} ;; esac\nexec {shutil.which("pgrep")} "$@"\n')


def test_the_button_waits_for_a_game_that_starts_late(deck):
    _steam_runs(deck, True)
    button = deck.start("--steam-appid", APP_ID, LUNA_STEAM_WAIT="0")
    deck.wait_for_line("steam")
    time.sleep(2)
    assert button.poll() is None
    server = deck.start_wineserver()
    deck.wait_for_line("luna")  # a game that ended by itself could be gone before the button looked again
    server.terminate()
    assert button.wait(20) == 0
    assert len(deck.lines("luna")) == 1


def test_the_default_wait_covers_an_update_of_the_game():
    assert 'LUNA_WAIT="${LUNA_WAIT:-1200}"' in luna.WRAPPER_SCRIPT
    assert "20 minutes" in luna.LAUNCH_SKIPPED[24]


@pytest.mark.parametrize("problem, code", [
    ("no prefix", 21), ("no luna", 22), ("no protontricks", 23), ("no game", 24), ("no steam", 25),
])
def test_the_button_gives_up_at_once_when_waiting_is_pointless(deck, problem, code):
    _steam_runs(deck, problem != "no steam")
    env = {"LUNA_STEAM_WAIT": "1"}
    if problem == "no prefix":
        env["STEAM_COMPAT_DATA_PATH"] = ""
    elif problem == "no luna":
        luna.luna_exe_path(deck.share).unlink()
    elif problem == "no protontricks":
        (deck.bin / "protontricks-launch").unlink()
        for name in ("bash", "env", "cat", "date", "dirname", "mkdir", "readlink"):  # and no protontricks of this computer
            (deck.bin / name).symlink_to(shutil.which(name))
        env["PATH"] = str(deck.bin)
    elif problem == "no game":
        env["LUNA_WAIT"] = "1"
    began = time.monotonic()
    button = deck.start("--steam-appid", APP_ID, **env)
    assert luna.wait_for_skip_reason(button) == luna.LAUNCH_SKIPPED[code]
    assert time.monotonic() - began < 10
    deck.wait_for_line("steam")  # the game was asked for all the same
    assert deck.lines("luna") == []


def test_the_game_and_luna_outlive_the_window(deck):
    (deck.prefix / "pfx").mkdir()
    code = (
        "import sys; from pathlib import Path; from unittest.mock import patch; from furokuya import luna\n"
        "with patch.object(luna, 'can_launch_with_luna', return_value=True), "
        f"patch.object(luna, 'find_compatdata_path', return_value=Path({str(deck.prefix)!r})):\n"
        f"    print(luna.launch_game_with_luna({APP_ID!r}, share_dir=Path({str(deck.share)!r})).pid)\n"
    )
    window = subprocess.run(
        [sys.executable, "-c", code], cwd=Path(__file__).resolve().parents[1], env=deck.env(LUNA_WAIT="30"),
        capture_output=True, text=True, timeout=30,
    )
    assert window.returncode == 0, window.stderr
    deck.wait_for_line("steam")
    deck.start_wineserver()  # only now, long after the window is gone
    deck.wait_for_line("luna")
    assert _alive(int(window.stdout))
