"""Right before a Steam file is replaced, Furokuya checks again: Steam is closed and the file is the one it read."""

import tempfile
from pathlib import Path
from types import SimpleNamespace

import pytest
import vdf

from scripts import add_to_steam
from furokuya import steam_guard
from furokuya import steam_launch_options as slo
from furokuya.non_steam_manager import NonSteamManager
from furokuya.shortcuts_vdf import load_shortcuts_vdf

APP = "900001"
SHORTCUT = "1234"
WRAPPER = Path("/w/luna-launch")
OPTION = f'"{WRAPPER}" %command%'
LAUNCHER = Path("/furokuya/bin/furokuya")
GAME = "/games/sample/start.exe"


class Steam:
    """One profile with a localconfig.vdf and a shortcuts.vdf, and every writer Furokuya has for them."""

    def __init__(self, tmp_path: Path):
        self.root = tmp_path / "Steam"
        self.user = self.root / "userdata" / "10001"
        self.config = self.user / "config"
        self.config.mkdir(parents=True)
        self.game = tmp_path / "new game"
        self.game.mkdir()
        (self.game / "start.exe").write_bytes(b"MZ")
        cover = SimpleNamespace(download_cover=lambda *a, **k: None)
        self.manager = NonSteamManager(self.root, SimpleNamespace(cache={}, catalog_state=lambda: (), get_cached_vns=dict), cover)
        self.write({"0": {"appid": int(SHORTCUT), "AppName": "Sample VN", "Exe": f'"{GAME}"', "LaunchOptions": OPTION},
                    "1": {"appid": 5, "AppName": "Furokuya", "Exe": f'"{LAUNCHER}"'}}, OPTION)

    def write(self, shortcuts=None, options=None) -> None:
        if shortcuts is not None:
            (self.config / "shortcuts.vdf").write_bytes(vdf.binary_dumps({"shortcuts": shortcuts}))
        if options is not None:
            apps = {APP: {"LaunchOptions": options}, "900002": {"playtime": "1"}}
            data = {"UserLocalConfigStore": {"Software": {"Valve": {"Steam": {"apps": apps}}}}}
            (self.config / "localconfig.vdf").write_text(vdf.dumps(data, pretty=True), encoding="utf-8")

    def snapshot(self) -> dict:
        return {path.name: path.read_bytes() for path in self.config.iterdir() if path.is_file()}

    def luna_off(self, app=APP, non_steam=False):
        return slo.apply_luna_launch_option(
            app, False, wrapper_path=WRAPPER, is_non_steam=non_steam, userdata_dirs=[self.user]
        )["success"]


def _own(steam: Steam) -> list:
    return [entry["Exe"] for entry in load_shortcuts_vdf(steam.config / "shortcuts.vdf")["shortcuts"].values()]


WRITERS = {
    "launch option": ("localconfig.vdf", lambda s: s.luna_off(), lambda s: OPTION not in _text(s)),
    "shortcut launch option": ("shortcuts.vdf", lambda s: s.luna_off(SHORTCUT, True), lambda s: OPTION not in _text(s)),
    "clear": (
        "localconfig.vdf",
        lambda s: slo.clear_luna_launch_options(wrapper_path=WRAPPER, userdata_dirs=[s.user])["success"],
        lambda s: OPTION not in _text(s),
    ),
    "register": (
        "shortcuts.vdf", lambda s: s.manager.register_non_steam_game(s.game, "New VN")[0],
        lambda s: f'"{s.game}/start.exe"' in _own(s),
    ),
    "remove": (
        "shortcuts.vdf", lambda s: s.manager.remove_non_steam_game("Sample VN", exe_path=GAME)[0],
        lambda s: f'"{GAME}"' not in _own(s),
    ),
    "script register": (
        "shortcuts.vdf", lambda s: add_to_steam.register_shortcut(Path("/new/furokuya"), s.root, [s.user]) == 1,
        lambda s: '"/new/furokuya"' in _own(s),
    ),
    "script remove": (
        "shortcuts.vdf", lambda s: add_to_steam.remove_shortcut(LAUNCHER, [s.user]) == 1,
        lambda s: f'"{LAUNCHER}"' not in _own(s),
    ),
    "script remove from every profile": (
        "shortcuts.vdf", lambda s: add_to_steam.remove_own_shortcuts(LAUNCHER, [s.user]) == (1, []),
        lambda s: f'"{LAUNCHER}"' not in _own(s),
    ),
}


def _text(steam: Steam) -> str:
    """The launch options of the file under test (the other file keeps its own)."""
    if steam.under_test == "shortcuts.vdf":
        return load_shortcuts_vdf(steam.config / "shortcuts.vdf")["shortcuts"]["0"]["LaunchOptions"]
    data = vdf.loads((steam.config / "localconfig.vdf").read_text(encoding="utf-8"))
    return data["UserLocalConfigStore"]["Software"]["Valve"]["Steam"]["apps"][APP]["LaunchOptions"]


@pytest.fixture(params=WRITERS)
def case(request, tmp_path, monkeypatch):
    monkeypatch.setattr(steam_guard, "is_steam_running", lambda **_kw: False)
    name, run, done = WRITERS[request.param]
    steam = Steam(tmp_path)
    steam.under_test = name
    return SimpleNamespace(steam=steam, path=steam.config / name, run=run, done=done)


def _while_writing(monkeypatch, path: Path, action, times: int = 1) -> list:
    """Run ``action`` while the new content of ``path`` is on its way to disk."""
    real, calls = tempfile.mkstemp, []

    def mkstemp(*args, **kwargs):
        if str(kwargs.get("prefix", "")).startswith(path.name) and len(calls) < times:
            calls.append(True)
            action()
        return real(*args, **kwargs)

    monkeypatch.setattr(tempfile, "mkstemp", mkstemp)
    return calls


def test_nothing_is_written_when_steam_starts_meanwhile(case, monkeypatch):
    before = case.steam.snapshot()
    started = []
    monkeypatch.setattr(steam_guard, "is_steam_running", lambda **_kw: bool(started))
    assert _while_writing(monkeypatch, case.path, lambda: started.append(True)) == []
    assert not case.run(case.steam)
    assert started, "the writer got as far as writing"
    assert case.steam.snapshot() == before, "no change, no temp file and no backup"


def test_a_file_that_changed_meanwhile_is_read_again(case, monkeypatch):
    def other_program():
        if case.path.name == "shortcuts.vdf":
            entries = load_shortcuts_vdf(case.path)["shortcuts"]
            case.steam.write(shortcuts={**entries, "7": {"appid": 7, "AppName": "Added meanwhile", "Exe": '"/x"'}})
        else:
            case.path.write_text(case.path.read_text(encoding="utf-8").replace('"playtime"\t\t"1"', '"playtime" "2"')
                                 .replace('"playtime" "1"', '"playtime" "2"'), encoding="utf-8")

    calls = _while_writing(monkeypatch, case.path, other_program)
    assert case.run(case.steam)
    assert calls and case.done(case.steam)
    if case.path.name == "shortcuts.vdf":
        assert '"/x"' in _own(case.steam)
    else:
        assert '"playtime" "2"' in case.path.read_text(encoding="utf-8")
    assert len(list(case.path.parent.glob(f"{case.path.name}.furokuya-*"))) == 1


def test_a_file_that_keeps_changing_is_left_alone(case, monkeypatch, capsys):
    count = []

    def other_program():
        count.append(True)
        case.path.write_bytes(original[: -len(marker)] + marker.replace(b"0", str(len(count) % 10).encode()))

    # Something harmless at the end that a rewrite would not keep as it is.
    marker = b"\x02n0\x00\x01\x00\x00\x00\x08" if case.path.name == "shortcuts.vdf" else b"\n// 0\n"
    if case.path.name == "shortcuts.vdf":
        original = case.path.read_bytes()[:-1] + marker
    else:
        original = case.path.read_bytes() + marker
    case.path.write_bytes(original)
    _while_writing(monkeypatch, case.path, other_program, times=100)
    assert not case.run(case.steam)
    assert 1 < len(count) < 20
    assert case.path.read_bytes()[: -len(marker)] == original[: -len(marker)]
    assert list(case.path.parent.glob(f"{case.path.name}.furokuya-*")) == []


def test_the_window_is_told_that_steam_runs(tmp_path, monkeypatch):
    steam = Steam(tmp_path)
    answers = iter([False])
    monkeypatch.setattr(steam_guard, "is_steam_running", lambda **_kw: next(answers, True))
    result = slo.apply_luna_launch_option(APP, False, wrapper_path=WRAPPER, userdata_dirs=[steam.user])
    assert result["steam_running"] is True and result["message"] == steam_guard.STEAM_RUNNING_MESSAGE
    answers = iter([False])
    result = slo.clear_luna_launch_options(wrapper_path=WRAPPER, userdata_dirs=[steam.user])
    assert result["steam_running"] is True and result["errors"] == [steam_guard.STEAM_RUNNING_MESSAGE]
    answers = iter([False])
    assert steam.manager.remove_non_steam_game("Sample VN", exe_path=GAME) == (False, steam_guard.STEAM_RUNNING_MESSAGE)
