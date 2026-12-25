"""Patch source and SMB settings: empty or UNC source, unset smb_path,
collision detection in SMB mode, and keeping the password out of logs."""
import json
import logging
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from vnpatchmanager.config_manager import ConfigManager
from vnpatchmanager.patch_execution import PatchExecutionEngine
from vnpatchmanager.patch_repository import (
    SMB_CONNECT_TIMEOUT,
    PatchRepository,
    redact_secret,
    smb_base_unc,
)

SECRET = "-".join(["sample", "share", "credential"])


def _smb_config(cm, **extra):
    cm.config["mode"] = "smb"
    cm.config["smb_server"] = "nas.example"
    cm.config["smb_share"] = "VNShare"
    cm.config["smb_username"] = "vnuser"
    cm.config["smb_password"] = SECRET
    cm.config.update(extra)


# --- unset smb_path / separators ------------------------------------------------


def test_unset_smb_path_scans_the_share_root(temp_config_dir):
    cm = ConfigManager()
    _smb_config(cm)
    cm.config.pop("smb_path", None)
    repo = PatchRepository(cm)
    listed = []

    def fake_listdir(path):
        listed.append(path)
        return []

    with patch("smbclient.register_session"), patch("smbclient.listdir", side_effect=fake_listdir), \
            patch("smbclient.open_file", side_effect=OSError(2, "none")):
        repo.refresh_patches()

    assert listed == [r"\\nas.example\VNShare"]


def test_none_smb_path_is_not_a_connection_error(temp_config_dir, caplog):
    cm = ConfigManager()
    _smb_config(cm, smb_path=None)
    repo = PatchRepository(cm)
    with patch("smbclient.register_session"), patch("smbclient.listdir", return_value=[]), \
            patch("smbclient.open_file", side_effect=OSError(2, "none")), \
            caplog.at_level(logging.ERROR):
        repo.refresh_patches()
    assert "SMB Connection Error" not in caplog.text


def test_smb_path_separators_are_normalised():
    cfg = {"smb_server": "nas.example", "smb_share": "VNShare", "smb_path": "/Patches/Sub\\Deep/"}
    assert smb_base_unc(cfg) == r"\\nas.example\VNShare\Patches\Sub\Deep"


# --- password kept out of logs --------------------------------------------------


def test_scan_connection_error_does_not_log_the_password(temp_config_dir, caplog):
    cm = ConfigManager()
    _smb_config(cm, smb_path="Patches")
    repo = PatchRepository(cm)
    with patch("smbclient.register_session", side_effect=Exception(f"auth failed for {SECRET}")), \
            caplog.at_level(logging.DEBUG):
        repo.refresh_patches()
    assert "auth failed" in caplog.text
    assert SECRET not in caplog.text


def test_redact_secret_ignores_empty_secret():
    assert redact_secret("boom", None) == "boom"
    assert redact_secret("boom", "") == "boom"
    assert redact_secret(f"x {SECRET} y", SECRET) == "x *** y"


# --- apply in SMB mode ----------------------------------------------------------


def _game(mock_steam_structure):
    g = mock_steam_structure["game1"]
    return {"name": g["name"], "path": g["path"], "library_path": g["library_path"]}


def _file_stat():
    st = MagicMock()
    st.st_mode = 0o100644
    return st


def _patch_data(*sources):
    return {
        "steam_app_id": 1001,
        "patch_source_dir": r"\\nas.example\VNShare\Patch1",
        "actions": [
            {"type": "copy_file", "source": name, "destination": "{game_dir}/" + name}
            for name in sources
        ],
    }


def test_apply_registers_its_own_smb_session(temp_config_dir, mock_steam_structure):
    cm = ConfigManager()
    _smb_config(cm)

    def fake_copy(src, dst):
        Path(dst).write_text("data")

    with patch("smbclient.register_session") as reg, \
            patch("smbclient.listdir", return_value=["a.dat"]), \
            patch("smbclient.stat", return_value=_file_stat()), \
            patch("smbclient.shutil.copyfile", side_effect=fake_copy):
        assert PatchExecutionEngine.apply_patch(
            _game(mock_steam_structure), _patch_data("a.dat"), cm, lambda m: None
        )
    # Apply connects with the same short wait as the library scan.
    reg.assert_called_once_with(
        "nas.example", username="vnuser", password=SECRET, connection_timeout=SMB_CONNECT_TIMEOUT
    )


def test_apply_connect_timeout_fails_cleanly_and_leaves_the_game_untouched(
    temp_config_dir, mock_steam_structure
):
    cm = ConfigManager()
    _smb_config(cm)
    game = _game(mock_steam_structure)
    before = sorted(p.name for p in Path(game["path"]).iterdir())
    with patch("smbclient.register_session", side_effect=TimeoutError("timed out")) as reg:
        with pytest.raises(Exception) as exc_info:
            PatchExecutionEngine.apply_patch(game, _patch_data("a.dat"), cm, lambda m: None)

    assert reg.call_args.kwargs["connection_timeout"] == SMB_CONNECT_TIMEOUT
    message = str(exc_info.value)
    assert "Could not connect to the SMB share" in message
    assert f"{SMB_CONNECT_TIMEOUT} seconds" in message
    assert SECRET not in message
    assert sorted(p.name for p in Path(game["path"]).iterdir()) == before
    assert not (Path(game["path"]) / ".backup").exists()


def test_apply_session_error_hides_the_password(temp_config_dir, mock_steam_structure):
    cm = ConfigManager()
    _smb_config(cm)
    with patch("smbclient.register_session", side_effect=Exception(f"bad login {SECRET}")):
        with pytest.raises(Exception) as exc_info:
            PatchExecutionEngine.apply_patch(
                _game(mock_steam_structure), _patch_data("a.dat"), cm, lambda m: None
            )
    assert "bad login" in str(exc_info.value)
    assert SECRET not in str(exc_info.value)


def test_apply_partial_smb_copy_leaves_the_game_untouched(temp_config_dir, mock_steam_structure):
    cm = ConfigManager()
    _smb_config(cm)
    game = _game(mock_steam_structure)
    before = sorted(p.name for p in Path(game["path"]).iterdir())
    calls = []

    def flaky_copy(src, dst):
        calls.append(src)
        if len(calls) == 2:
            raise OSError("connection reset")
        Path(dst).write_text("data")

    with patch("smbclient.register_session"), \
            patch("smbclient.listdir", return_value=["a.dat", "b.dat"]), \
            patch("smbclient.stat", return_value=_file_stat()), \
            patch("smbclient.shutil.copyfile", side_effect=flaky_copy):
        with pytest.raises(OSError):
            PatchExecutionEngine.apply_patch(game, _patch_data("a.dat", "b.dat"), cm, lambda m: None)

    assert sorted(p.name for p in Path(game["path"]).iterdir()) == before
    assert not (Path(game["path"]) / "a.dat").exists()


@pytest.mark.parametrize("name, clean", [("new.dat", False), ("already_patched.dat", True)])
def test_apply_detects_pre_patched_files_in_smb_mode(temp_config_dir, mock_steam_structure, name, clean):
    cm = ConfigManager()
    _smb_config(cm)
    game = _game(mock_steam_structure)
    # The game already holds a file identical to one in the patch. That says something
    # only where the patch installs it: the same contents under another name are chance.
    (Path(game["path"]) / name).write_text("patch bytes")

    def fake_copy(src, dst):
        Path(dst).write_text("patch bytes")

    with patch("smbclient.register_session"), \
            patch("smbclient.listdir", return_value=["new.dat"]), \
            patch("smbclient.stat", return_value=_file_stat()), \
            patch("smbclient.shutil.copyfile", side_effect=fake_copy):
        assert PatchExecutionEngine.apply_patch(game, _patch_data("new.dat"), cm, lambda m: None)

    manifests = list((Path(game["path"]) / ".backup").glob("backup_*/manifest.json"))
    assert len(manifests) == 1
    manifest = json.loads(manifests[0].read_text())
    assert manifest["is_clean_original"] is clean
    assert manifest["detected_collisions"] == ([] if clean else [name])


# --- patch status with an unknown source ----------------------------------------

_ACTIONS = [{"type": "copy_file", "source": "stock.dat", "destination": "{game_dir}/"}]


@pytest.mark.parametrize("source", ["", "   ", r"\\nas.example\VNShare\Patch1", "//nas.example/VNShare/Patch1"])
def test_status_ignores_an_unknown_patch_source(tmp_path, monkeypatch, source):
    game = tmp_path / "Game"
    game.mkdir()
    (game / "stock.dat").write_text("stock file the game ships")
    # An empty source must not mean "the current directory".
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    (cwd / "stock.dat").write_text("other")
    monkeypatch.chdir(cwd)
    data = {"steam_app_id": 900001, "patch_source_dir": source, "actions": _ACTIONS}
    assert PatchExecutionEngine.get_patch_status(game, data) is False


def test_status_still_uses_a_real_local_source(tmp_path):
    game = tmp_path / "Game"
    game.mkdir()
    (game / "extra.rpa").write_text("x")
    src = tmp_path / "missing_source"
    data = {
        "steam_app_id": 900001,
        "patch_source_dir": str(src),
        "actions": [{"type": "copy_file", "source": "extra.rpa", "destination": "{game_dir}/"}],
    }
    assert PatchExecutionEngine.get_patch_status(game, data) is True


def test_status_tracking_file_wins_even_with_unknown_source(tmp_path):
    game = tmp_path / "Game"
    game.mkdir()
    (game / ".patch_applied.json").write_text("{}")
    data = {"steam_app_id": 900001, "patch_source_dir": "", "actions": _ACTIONS}
    assert PatchExecutionEngine.get_patch_status(game, data) is True


# --- how the fields may be typed --------------------------------------------------------


@pytest.mark.parametrize("server, share, path, expected", [
    (" nas.example ", " VNShare ", " Patches ", r"\\nas.example\VNShare\Patches"),
    (r"\\nas.example", "VNShare", "", r"\\nas.example\VNShare"),
    ("smb://nas.example/", "/VNShare/", "", r"\\nas.example\VNShare"),
    ("SMB://someone@nas.example", "VNShare", "", r"\\nas.example\VNShare"),
    (r"\\nas.example\VNShare\Patches", "", "", r"\\nas.example\VNShare\Patches"),
    ("smb://nas.example/VNShare", "", "Patches", r"\\nas.example\VNShare\Patches"),
    ("smb://nas.example/Other", "VNShare", "", r"\\nas.example\VNShare"),
    ("nas.example", "VNShare/Patches", "Sub", r"\\nas.example\VNShare\Patches\Sub"),
])
def test_ways_to_type_the_share(server, share, path, expected):
    assert smb_base_unc({"smb_server": server, "smb_share": share, "smb_path": path}) == expected


def test_the_login_uses_the_cleaned_fields(temp_config_dir):
    cm = ConfigManager()
    _smb_config(cm, smb_server=r" \\nas.example ", smb_username=" vnuser ")
    with patch("smbclient.register_session") as reg, patch("smbclient.listdir", return_value=[]):
        PatchRepository(cm).refresh_patches()
    assert reg.call_args.args == ("nas.example",)
    assert reg.call_args.kwargs["username"] == "vnuser" and reg.call_args.kwargs["password"] == SECRET


def test_a_server_without_a_share_is_not_set_up(temp_config_dir):
    cm = ConfigManager()
    _smb_config(cm, smb_share=" ", smb_path="Patches")
    repo = PatchRepository(cm)
    with patch("smbclient.register_session") as reg:
        repo.refresh_patches()
    assert repo.scan_status.state == "not_configured" and not reg.called
