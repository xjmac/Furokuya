"""Clearing the LunaTranslator option finds every spelling and never claims a clear it did not make."""

from pathlib import Path

import pytest
import vdf

from vnpatchmanager import steam_guard
from vnpatchmanager import steam_launch_options as slo
from vnpatchmanager.shortcuts_vdf import load_shortcuts_vdf

APP = "900001"


@pytest.fixture(autouse=True)
def steam_closed(monkeypatch):
    monkeypatch.setattr(steam_guard, "is_steam_running", lambda **_kw: False)


@pytest.fixture
def wrapper(tmp_path) -> Path:
    return tmp_path / "bin" / "luna-launch"


def _write_config(user: Path, data: dict) -> Path:
    path = user / "config" / "localconfig.vdf"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(vdf.dumps(data, pretty=True), encoding="utf-8")
    return path


def _config(options: str, app_id: str = APP) -> dict:
    return {"UserLocalConfigStore": {"Software": {"Valve": {"Steam": {"apps": {app_id: {"LaunchOptions": options}}}}}}}


def test_clear_and_switch_ignore_the_case_of_steam_key_names(tmp_path, wrapper):
    user = tmp_path / "userdata" / "10001"
    option = f'"{wrapper}" %command% -a'
    data = {"userlocalconfigstore": {"software": {"valve": {"steam": {"Apps": {APP: {"launchoptions": option}}}}}}}
    cfg = _write_config(user, data)
    shortcuts = user / "config" / "shortcuts.vdf"
    entry = {"AppId": -5, "appname": "Sample VN", "launchoptions": option}
    shortcuts.write_bytes(vdf.binary_dumps({"Shortcuts": {"0": entry}}))

    shortcut_id = str(-5 + 0x100000000)
    for app_id, non_steam in ((APP, False), (shortcut_id, True)):
        assert slo.read_luna_launch_option(app_id, wrapper_path=wrapper, is_non_steam=non_steam, userdata_dirs=[user])

    result = slo.clear_luna_launch_options(wrapper_path=wrapper, userdata_dirs=[user])

    assert result["success"] is True and result["changed"] == 2
    cleared = vdf.loads(cfg.read_text(encoding="utf-8"))
    assert cleared["userlocalconfigstore"]["software"]["valve"]["steam"]["Apps"][APP] == {"launchoptions": "%command% -a"}
    assert vdf.binary_loads(shortcuts.read_bytes()) == {"Shortcuts": {"0": {**entry, "launchoptions": "%command% -a"}}}


def test_enabling_keeps_the_files_own_key_spelling(tmp_path, wrapper):
    user = tmp_path / "userdata" / "10001"
    cfg = _write_config(
        user, {"UserLocalConfigStore": {"Software": {"valve": {"Steam": {"apps": {APP: {"launchoptions": "-a"}}}}}}}
    )
    assert slo.apply_luna_launch_option(APP, True, wrapper_path=wrapper, userdata_dirs=[user])["success"] is True
    entry = vdf.loads(cfg.read_text(encoding="utf-8"))["UserLocalConfigStore"]["Software"]["valve"]["Steam"]["apps"][APP]
    assert entry == {"launchoptions": f'"{wrapper}" %command% -a'}


def test_clear_reports_an_option_it_leaves_alone(tmp_path, wrapper):
    user = tmp_path / "userdata" / "10001"
    data = _config(f'bash "{wrapper}" %command%')
    data["UserLocalConfigStore"]["Software"]["Valve"]["Steam"]["apps"]["900002"] = {"LaunchOptions": f'"{wrapper}" %command%'}
    cfg = _write_config(user, data)

    result = slo.clear_luna_launch_options(wrapper_path=wrapper, userdata_dirs=[user])

    apps = vdf.loads(cfg.read_text(encoding="utf-8"))["UserLocalConfigStore"]["Software"]["Valve"]["Steam"]["apps"]
    assert apps[APP]["LaunchOptions"] == f'bash "{wrapper}" %command%'
    assert apps["900002"]["LaunchOptions"] == ""
    assert result["changed"] == 1
    assert result["success"] is False
    assert len(result["errors"]) == 1 and f"apps/{APP}/LaunchOptions" in result["errors"][0]


def test_clear_reports_the_wrapper_named_outside_an_app(tmp_path, wrapper):
    user = tmp_path / "userdata" / "10001"
    data = _config("")
    data["UserLocalConfigStore"]["Elsewhere"] = {"LaunchOptions": f'"{wrapper}" %command%'}
    before = _write_config(user, data).read_bytes()
    result = slo.clear_luna_launch_options(wrapper_path=wrapper, userdata_dirs=[user])
    assert result["success"] is False and "Elsewhere/LaunchOptions" in result["errors"][0]
    assert (user / "config" / "localconfig.vdf").read_bytes() == before


def test_clear_leaves_files_that_never_held_the_wrapper_byte_for_byte(tmp_path, wrapper):
    user = tmp_path / "userdata" / "10001"
    data = _config("%command%")
    data["UserLocalConfigStore"]["Software"]["Valve"]["Steam"]["apps"]["900002"] = {"LaunchOptions": " -a  "}
    cfg = _write_config(user, data)
    before = cfg.read_bytes()
    assert slo.clear_luna_launch_options(wrapper_path=wrapper, userdata_dirs=[user]) == {
        "success": True, "changed": 0, "backups": [], "errors": []
    }
    assert cfg.read_bytes() == before


def test_switching_off_an_option_vnpm_does_not_edit_is_not_reported_as_done(tmp_path, wrapper):
    user = tmp_path / "userdata" / "10001"
    cfg = _write_config(user, _config(f'bash "{wrapper}" %command%'))
    before = cfg.read_bytes()
    result = slo.apply_luna_launch_option(APP, False, wrapper_path=wrapper, userdata_dirs=[user])
    assert result["success"] is False
    assert "still starts" in result["message"] and "Launch Options" in result["message"]
    assert cfg.read_bytes() == before


def test_switching_off_reports_a_second_profile_that_could_not_be_written(tmp_path, wrapper, monkeypatch):
    users = [tmp_path / "userdata" / name for name in ("10001", "10002")]
    cfgs = [_write_config(user, _config(f'"{wrapper}" %command%')) for user in users]
    real = slo._atomic_write_text

    def second_fails(path, text, **options):
        if path == cfgs[1]:
            raise OSError("disk full")
        real(path, text, **options)

    monkeypatch.setattr(slo, "_atomic_write_text", second_fails)
    result = slo.apply_luna_launch_option(APP, False, wrapper_path=wrapper, userdata_dirs=users)
    assert result["success"] is False and "disk full" in result["message"]


def test_a_normal_shortcuts_file_keeps_its_top_level_key(tmp_path, wrapper):
    path = tmp_path / "userdata" / "10001" / "config" / "shortcuts.vdf"
    path.parent.mkdir(parents=True)
    path.write_bytes(vdf.binary_dumps({"shortcuts": {"0": {"AppName": "Sample VN", "LaunchOptions": f'"{wrapper}" %command%'}}}))
    result = slo.clear_luna_launch_options(wrapper_path=wrapper, userdata_dirs=[path.parent.parent])
    assert result["success"] is True
    assert load_shortcuts_vdf(path) == {"shortcuts": {"0": {"AppName": "Sample VN", "LaunchOptions": ""}}}
