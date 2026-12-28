"""A Steam file that Furokuya could not write back unchanged is left alone. Harmless formatting does not count."""

import time
from pathlib import Path

import pytest
import vdf

from furokuya import steam_guard
from furokuya import steam_launch_options as slo
from furokuya.non_steam_manager import NonSteamManager

APP = "900001"
WRAPPER = Path("/w/luna-launch")
OPTION = '\\"/w/luna-launch\\" %command%'


@pytest.fixture(autouse=True)
def steam_closed(monkeypatch):
    monkeypatch.setattr(steam_guard, "is_steam_running", lambda **_kw: False)


def _config(extra: str = "", app_extra: str = "", options: str = OPTION) -> str:
    return (
        '"UserLocalConfigStore"\n{\n\t"Software"\n\t{\n\t\t"Valve"\n\t\t{\n\t\t\t"Steam"\n\t\t\t{\n\t\t\t\t"apps"\n\t\t\t\t{\n'
        f'\t\t\t\t\t"{APP}"\n\t\t\t\t\t{{\n\t\t\t\t\t\t"LaunchOptions"\t\t"{options}"\n{app_extra}\t\t\t\t\t}}\n'
        f"\t\t\t\t}}\n\t\t\t}}\n\t\t}}\n\t}}\n{extra}}}\n"
    )


@pytest.fixture
def user(tmp_path) -> Path:
    path = tmp_path / "Steam" / "userdata" / "10001"
    (path / "config").mkdir(parents=True)
    return path


def _switch_off(user: Path, raw: bytes, name: str = "localconfig.vdf", app: str = APP) -> dict:
    (user / "config" / name).write_bytes(raw)
    return slo.apply_luna_launch_option(
        app, False, wrapper_path=WRAPPER, is_non_steam=name == "shortcuts.vdf", userdata_dirs=[user]
    )


LOSSY = {
    "same section twice": _config('\t"friends"\n\t{\n\t\t"1"\t"a"\n\t}\n\t"other"\t"x"\n\t"friends"\n\t{\n\t\t"2"\t"b"\n\t}\n'),
    "same entry twice": _config('\t"name"\t"a"\n\t"name"\t"b"\n'),
    "condition": _config('\t"name"\t"a" [$WIN32]\n'),
    "two entries on one line": _config('\t"name" "a" "name2" "b"\n'),
}


@pytest.mark.parametrize("case", LOSSY)
def test_a_localconfig_that_would_lose_something_is_left_alone(user, case):
    raw = LOSSY[case].encode()
    result = _switch_off(user, raw)
    assert result["success"] is False and "left the file alone" in result["message"]
    cleared = slo.clear_luna_launch_options(wrapper_path=WRAPPER, userdata_dirs=[user])
    assert cleared["success"] is False and "left the file alone" in cleared["errors"][0]
    assert {p.name: p.read_bytes() for p in (user / "config").iterdir()} == {"localconfig.vdf": raw}


def test_text_that_is_not_utf8_is_left_alone(user):
    raw = _config('\t"name"\t"caf\xe9"\n').encode("latin-1")
    assert _switch_off(user, raw)["success"] is False
    assert (user / "config" / "localconfig.vdf").read_bytes() == raw


HARMLESS = {
    "as Steam writes it": _config('\t"name"\t\t"caf\u00e9 \\\\server\\\\share \\"quoted\\" what\'s?"\n\t"empty"\n\t{\n\t}\n'),
    "spaces, Windows line ends and a comment": _config('  "name"   "a"   // note\n// more { "x"\n\n').replace("\n", "\r\n"),
    "bare words": _config("\tname value\n"),
    "a value over two lines": _config('\t"name"\t"first\nsecond"\n'),
    "names that differ in case": _config('\t"Name"\t"a"\n\t"name"\t"b"\n'),
    "byte order mark": "\ufeff" + _config(),
    "brackets inside a value": _config('\t"name"\t"[$WIN32] {x} // y"\n'),
}


@pytest.mark.parametrize("case", HARMLESS)
def test_harmless_formatting_does_not_stop_a_change(user, case):
    raw = HARMLESS[case].encode()
    before = vdf.loads(raw.decode("utf-8-sig"))
    result = _switch_off(user, raw)
    assert result["success"] is True, result["message"]
    after = vdf.loads((user / "config" / "localconfig.vdf").read_text(encoding="utf-8"))
    apps = before["UserLocalConfigStore"]["Software"]["Valve"]["Steam"]["apps"]
    assert apps[APP].pop("LaunchOptions") == f'"{WRAPPER}" %command%'
    assert after["UserLocalConfigStore"]["Software"]["Valve"]["Steam"]["apps"][APP].pop("LaunchOptions") == ""
    assert after == before


def test_a_file_that_needs_no_change_is_not_judged(user):
    raw = LOSSY["same entry twice"].replace(OPTION, "-a").encode()
    assert _switch_off(user, raw)["success"] is True


def test_clear_does_not_claim_success_for_an_option_hidden_by_a_second_one(user):
    raw = _config(app_extra='\t\t\t\t\t\t"LaunchOptions"\t\t"-a"\n').encode()
    (user / "config" / "localconfig.vdf").write_bytes(raw)
    cleared = slo.clear_luna_launch_options(wrapper_path=WRAPPER, userdata_dirs=[user])
    assert cleared["success"] is False and "still names" in cleared["errors"][0]
    assert (user / "config" / "localconfig.vdf").read_bytes() == raw


def test_a_large_localconfig_is_still_quick(user):
    extra = "".join(f'\t"app{n}"\n\t{{\n\t\t"LastPlayed"\t\t"17{n:08}"\n\t\t"name"\t\t"Sample \\"{n}\\""\n\t}}\n' for n in range(30000))
    raw = _config(extra).encode()
    assert len(raw) > 2_000_000
    started = time.monotonic()
    assert _switch_off(user, raw)["success"] is True
    assert time.monotonic() - started < 15


def _shortcut(name: bytes = b"Sample VN", more: bytes = b"") -> bytes:
    option = f'"{WRAPPER}" %command%'.encode()
    return (b"\x00shortcuts\x00\x000\x00\x02appid\x00\xd2\x04\x00\x00\x01AppName\x00" + name
            + b'\x00\x01Exe\x00"/games/a.exe"\x00\x01LaunchOptions\x00' + option + b"\x00" + more + b"\x08\x08\x08")


@pytest.mark.parametrize("raw", [
    _shortcut(name="VN \u3042".encode("shift_jis") + b"\x81"),
    _shortcut(more=b"\x01LaunchOptions\x00-second\x00"),
], ids=["not utf-8", "same field twice"])
def test_a_shortcuts_file_that_would_lose_something_is_left_alone(user, tmp_path, raw):
    result = _switch_off(user, raw, "shortcuts.vdf", "1234")
    if "second" in str(raw):  # the parser only shows the last one
        slo.apply_luna_launch_option("1234", True, wrapper_path=WRAPPER, is_non_steam=True, userdata_dirs=[user])
    else:
        assert result["success"] is False and "left the file alone" in result["message"]
    manager = NonSteamManager(user.parent.parent, type("Scanner", (), {"cache": {}, "get_cached_vns": lambda self: {}})(), object())
    game = tmp_path / "game"
    game.mkdir()
    (game / "start.exe").write_bytes(b"MZ")
    ok, message, _ = manager.register_non_steam_game(game, "New VN", custom_artwork={"portrait": None})
    assert ok is False and "left the file alone" in message
    ok, message = manager.remove_non_steam_game("Sample VN", exe_path="/games/a.exe")
    assert ok is False and "left the file alone" in message
    assert {p.name: p.read_bytes() for p in (user / "config").iterdir()} == {"shortcuts.vdf": raw}


def test_every_kind_of_shortcut_value_survives(user):
    more = b"\x03scale\x00\x00\x00\xc0\x3f\x07big\x00" + b"\xff" * 8 + b"\x00tags\x00\x010\x00x\x00\x08"
    result = _switch_off(user, _shortcut(more=more), "shortcuts.vdf", "1234")
    assert result["success"] is True, result["message"]
    assert more in (user / "config" / "shortcuts.vdf").read_bytes()
