"""
Comprehensive unit tests for CodecFixer module.
"""

from unittest.mock import patch
import vdf

from vnpatchmanager.codec_fixer import CodecFixer
from vnpatchmanager.steam_scanner import SteamScanner


def test_find_game_prefix_none_when_no_steam_root():
    with patch.object(SteamScanner, "get_steam_root", return_value=None):
        assert CodecFixer.find_game_prefix("12345") is None


def test_find_game_prefix_primary_root(tmp_path):
    steam_root = tmp_path / "Steam"
    pfx_dir = steam_root / "steamapps" / "compatdata" / "12345" / "pfx"
    pfx_dir.mkdir(parents=True)
    (pfx_dir / "user.reg").write_text("[test]")

    with patch.object(SteamScanner, "get_steam_root", return_value=steam_root):
        found = CodecFixer.find_game_prefix("12345")
        assert found == pfx_dir


def test_find_game_prefix_custom_library(tmp_path):
    steam_root = tmp_path / "Steam"
    steamapps = steam_root / "steamapps"
    steamapps.mkdir(parents=True)

    custom_lib = tmp_path / "SDCard"
    custom_pfx = custom_lib / "steamapps" / "compatdata" / "99999" / "pfx"
    custom_pfx.mkdir(parents=True)
    (custom_pfx / "user.reg").write_text("[test]")

    # Create libraryfolders.vdf
    vdf_content = {
        "libraryfolders": {
            "0": {"path": str(steam_root)},
            "1": {"path": str(custom_lib)},
        }
    }
    (steamapps / "libraryfolders.vdf").write_text(vdf.dumps(vdf_content))

    with patch.object(SteamScanner, "get_steam_root", return_value=steam_root):
        found = CodecFixer.find_game_prefix("99999")
        assert found == custom_pfx


def test_find_game_prefix_not_found(tmp_path):
    steam_root = tmp_path / "Steam"
    (steam_root / "steamapps").mkdir(parents=True)

    with patch.object(SteamScanner, "get_steam_root", return_value=steam_root):
        assert CodecFixer.find_game_prefix("55555") is None


def test_apply_video_fixes_prefix_not_found():
    with patch.object(CodecFixer, "find_game_prefix", return_value=None):
        success, msg = CodecFixer.apply_video_fixes("11111")
        assert success is False
        assert "not found" in msg.lower()


def test_apply_video_fixes_user_reg_missing(tmp_path):
    pfx_dir = tmp_path / "pfx"
    pfx_dir.mkdir()
    with patch.object(CodecFixer, "find_game_prefix", return_value=pfx_dir):
        success, msg = CodecFixer.apply_video_fixes("11111")
        assert success is False
        assert "user.reg not found" in msg


def test_apply_video_fixes_new_section(tmp_path):
    pfx_dir = tmp_path / "pfx"
    pfx_dir.mkdir()
    user_reg = pfx_dir / "user.reg"
    user_reg.write_text('WINE REGISTRY Version 2\n;; All keys relative to \\\\User\n\n[Software\\\\Wine]\n"Version"="1.0"\n')

    with patch.object(CodecFixer, "find_game_prefix", return_value=pfx_dir):
        success, msg = CodecFixer.apply_video_fixes("22222")
        assert success is True
        assert "Successfully applied" in msg

        # Verify user.reg was updated
        content = user_reg.read_text()
        assert "DllOverrides" in content
        assert '"mfplay"="native,builtin"' in content
        assert '"quartz"="native,builtin"' in content

        # Verify backup was created
        backup_reg = pfx_dir / "user.reg.vnpm_bak"
        assert backup_reg.exists()
        assert "DllOverrides" not in backup_reg.read_text()


def test_apply_video_fixes_existing_section(tmp_path):
    pfx_dir = tmp_path / "pfx"
    pfx_dir.mkdir()
    user_reg = pfx_dir / "user.reg"
    initial_content = (
        'WINE REGISTRY Version 2\n\n'
        '[Software\\\\Wine\\\\DllOverrides]\n'
        '"d3d9"="builtin"\n\n'
        '[Software\\\\Other]\n'
        '"Key"="Val"\n'
    )
    user_reg.write_text(initial_content)

    with patch.object(CodecFixer, "find_game_prefix", return_value=pfx_dir):
        success, msg = CodecFixer.apply_video_fixes("33333")
        assert success is True

        content = user_reg.read_text()
        assert '"d3d9"="builtin"' in content
        assert '"mfplay"="native,builtin"' in content
        assert '"quartz"="native,builtin"' in content


def test_apply_video_fixes_atomic_replace_failure(tmp_path):
    pfx_dir = tmp_path / "pfx"
    pfx_dir.mkdir()
    user_reg = pfx_dir / "user.reg"
    user_reg.write_text('WINE REGISTRY Version 2\n')

    with patch.object(CodecFixer, "find_game_prefix", return_value=pfx_dir), \
         patch("os.replace", side_effect=OSError("Disk full")):
        success, msg = CodecFixer.apply_video_fixes("44444")
        assert success is False
        assert "Failed to apply fixes" in msg
    assert user_reg.read_text() == 'WINE REGISTRY Version 2\n'
    assert [path.name for path in pfx_dir.iterdir()] == ["user.reg"]


# Wine writes "[key] <unix seconds>" and a "#time=" line under each key.
TIMESTAMPED_REG = (
    "WINE REGISTRY Version 2\n"
    ";; All keys relative to \\\\User\\\\S-1-5-21-0-0-0-1000\n"
    "\n"
    "#arch=win64\n"
    "\n"
    "[Software\\\\Wine\\\\DllOverrides] 1700000000\n"
    "#time=1da0000000000000\n"
    '"d3d11"="native,builtin"\n'
    "\n"
    "[Software\\\\Wine\\\\Fonts] 1700000000\n"
    "#time=1da0000000000000\n"
)


def _prefix(tmp_path, text):
    pfx = tmp_path / "compatdata" / "900001" / "pfx"
    pfx.mkdir(parents=True)
    (pfx / "user.reg").write_text(text, encoding="utf-8")
    return pfx


def test_timestamped_header_gets_overrides_inside_its_section(tmp_path):
    pfx = _prefix(tmp_path, TIMESTAMPED_REG)
    with patch.object(CodecFixer, "find_game_prefix", return_value=pfx):
        ok, message = CodecFixer.apply_video_fixes("900001")
    after = (pfx / "user.reg").read_text(encoding="utf-8")

    assert ok is True
    assert "Successfully applied" in message
    for dll, mode in CodecFixer.DLL_OVERRIDES.items():
        assert after.count(f'"{dll}"="{mode}"') == 1
    # Existing keys and the Fonts section are untouched, and no second section is added.
    assert '"d3d11"="native,builtin"' in after
    assert after.count("DllOverrides]") == 1
    assert after.index('"wmp"=') < after.index("[Software\\\\Wine\\\\Fonts]")
    assert (pfx / "user.reg.vnpm_bak").read_text(encoding="utf-8") == TIMESTAMPED_REG


def test_second_run_reports_no_change_and_leaves_file_alone(tmp_path):
    pfx = _prefix(tmp_path, TIMESTAMPED_REG)
    with patch.object(CodecFixer, "find_game_prefix", return_value=pfx):
        CodecFixer.apply_video_fixes("900001")
        first = (pfx / "user.reg").read_text(encoding="utf-8")
        with patch("vnpatchmanager.codec_fixer.atomic_write_text") as writer:
            ok, message = CodecFixer.apply_video_fixes("900001")
    assert ok is True
    assert "No change" in message
    assert "Successfully" not in message
    writer.assert_not_called()
    assert (pfx / "user.reg").read_text(encoding="utf-8") == first


def test_the_backup_keeps_the_registry_from_before_the_first_fix(tmp_path):
    pfx = _prefix(tmp_path, TIMESTAMPED_REG)
    with patch.object(CodecFixer, "find_game_prefix", return_value=pfx):
        assert CodecFixer.apply_video_fixes("900001")[0] is True
        # Something else changes the registry, so the next run has work to do again.
        (pfx / "user.reg").write_text(TIMESTAMPED_REG.replace("Fonts", "Changed"), encoding="utf-8")
        success, message = CodecFixer.apply_video_fixes("900001")
    assert success is True and "No change" not in message
    assert (pfx / "user.reg.vnpm_bak").read_text(encoding="utf-8") == TIMESTAMPED_REG


def test_wrong_value_is_corrected_in_place(tmp_path):
    text = TIMESTAMPED_REG.replace('"d3d11"=', '"quartz"="builtin"\n"d3d11"=')
    pfx = _prefix(tmp_path, text)
    with patch.object(CodecFixer, "find_game_prefix", return_value=pfx):
        ok, _ = CodecFixer.apply_video_fixes("900001")
    after = (pfx / "user.reg").read_text(encoding="utf-8")
    assert ok is True
    assert '"quartz"="builtin"' not in after
    assert after.count('"quartz"=') == 1


def _fake_proc(tmp_path, pid, comm, prefix):
    proc = tmp_path / "proc"
    entry = proc / str(pid)
    entry.mkdir(parents=True)
    (entry / "comm").write_text(comm + "\n")
    (entry / "environ").write_bytes(b"HOME=/home/user\0WINEPREFIX=" + str(prefix).encode() + b"\0")
    return proc


def test_prefix_in_use_matches_wineserver_for_that_prefix(tmp_path):
    pfx = _prefix(tmp_path, TIMESTAMPED_REG)
    proc = _fake_proc(tmp_path, 4242, "wineserver", pfx)
    assert CodecFixer.prefix_in_use(pfx, proc_root=proc) is True
    other = tmp_path / "other" / "pfx"
    other.mkdir(parents=True)
    assert CodecFixer.prefix_in_use(other, proc_root=proc) is False


def test_prefix_in_use_ignores_other_processes(tmp_path):
    pfx = _prefix(tmp_path, TIMESTAMPED_REG)
    proc = _fake_proc(tmp_path, 4243, "python3", pfx)
    assert CodecFixer.prefix_in_use(pfx, proc_root=proc) is False


def test_apply_refuses_while_prefix_wineserver_runs(tmp_path):
    pfx = _prefix(tmp_path, TIMESTAMPED_REG)
    with patch.object(CodecFixer, "find_game_prefix", return_value=pfx), \
         patch.object(CodecFixer, "prefix_in_use", return_value=True):
        ok, message = CodecFixer.apply_video_fixes("900001")
    assert ok is False
    assert "still running" in message
    assert (pfx / "user.reg").read_text(encoding="utf-8") == TIMESTAMPED_REG
    assert not (pfx / "user.reg.vnpm_bak").exists()


def test_apply_locks_the_prefix(tmp_path):
    from contextlib import contextmanager

    pfx = _prefix(tmp_path, TIMESTAMPED_REG)
    taken = []

    @contextmanager
    def fake_lock(path, **_options):
        taken.append(path)
        yield

    with patch.object(CodecFixer, "find_game_prefix", return_value=pfx), \
         patch("vnpatchmanager.codec_fixer.install_lock", fake_lock):
        CodecFixer.apply_video_fixes("900001")
    assert taken == [pfx]
