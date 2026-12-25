from pathlib import Path
from unittest.mock import patch, MagicMock
import pytest
import vdf
from vnpatchmanager import SteamScanner


@pytest.mark.steam_root_lookup
def test_get_steam_root_paths(tmp_path, monkeypatch):
    fake_home = tmp_path / "home_user"
    fake_home.mkdir()
    monkeypatch.setattr(Path, "home", lambda: fake_home)

    # Initially none exist -> returns None
    assert SteamScanner.get_steam_root() is None

    # Test fallback 3: .steam/root
    steam_root_3 = fake_home / ".steam" / "root"
    (steam_root_3 / "steamapps").mkdir(parents=True)
    assert SteamScanner.get_steam_root() == steam_root_3

    # Test fallback 2: .steam/steam (higher priority than .steam/root)
    steam_root_2 = fake_home / ".steam" / "steam"
    (steam_root_2 / "steamapps").mkdir(parents=True)
    assert SteamScanner.get_steam_root() == steam_root_2

    # Test path 1: .local/share/Steam (highest priority)
    steam_root_1 = fake_home / ".local" / "share" / "Steam"
    (steam_root_1 / "steamapps").mkdir(parents=True)
    assert SteamScanner.get_steam_root() == steam_root_1


def test_get_installed_games_no_steam_root(caplog):
    with patch.object(SteamScanner, "get_steam_root", return_value=None):
        games = SteamScanner.get_installed_games()
        assert games == {}
        assert "Steam installation not found" in caplog.text


def test_get_installed_games_no_library_vdf(tmp_path):
    fake_steam = tmp_path / "steam_no_vdf"
    (fake_steam / "steamapps").mkdir(parents=True)
    with patch.object(SteamScanner, "get_steam_root", return_value=fake_steam):
        games = SteamScanner.get_installed_games()
        assert games == {}


def test_get_installed_games_success(mock_steam_structure):
    steam_root = mock_steam_structure["steam_root"]
    with patch.object(SteamScanner, "get_steam_root", return_value=steam_root):
        games = SteamScanner.get_installed_games()

    assert len(games) == 2
    assert "900001" in games
    assert "900002" in games

    game1 = games["900001"]
    assert game1["name"] == "Synthetic VN Alpha"
    assert game1["path"] == mock_steam_structure["game1"]["path"]
    assert game1["library_path"] == mock_steam_structure["game1"]["library_path"]
    assert game1["steam_app_id"] == "900001"

    game2 = games["900002"]
    assert game2["name"] == "Synthetic VN Beta"
    assert game2["path"] == mock_steam_structure["game2"]["path"]
    assert game2["library_path"] == mock_steam_structure["game2"]["library_path"]
    assert game2["steam_app_id"] == "900002"


def test_get_installed_games_corrupted_acf_and_vdf(mock_steam_structure, caplog):
    steam_root = mock_steam_structure["steam_root"]
    steamapps = steam_root / "steamapps"

    # Add a broken ACF file
    bad_acf = steamapps / "appmanifest_9999.acf"
    bad_acf.write_text("INVALID { { VDF CONTENT")

    with patch.object(SteamScanner, "get_steam_root", return_value=steam_root):
        games = SteamScanner.get_installed_games()

    # Valid games should still load
    assert "900001" in games
    assert "900002" in games
    assert "Failed to parse" in caplog.text


def test_get_installed_games_corrupted_library_vdf(mock_steam_structure, caplog):
    steam_root = mock_steam_structure["steam_root"]
    vdf_file = steam_root / "steamapps" / "libraryfolders.vdf"
    vdf_file.write_text('"unclosed_key" { "unterminated_val"')

    with patch.object(SteamScanner, "get_steam_root", return_value=steam_root):
        games = SteamScanner.get_installed_games()

    assert list(games) == ["900001"]
    assert "Error reading libraryfolders.vdf" in caplog.text


def test_get_installed_games_nonexistent_library_path(mock_steam_structure):
    steam_root = mock_steam_structure["steam_root"]
    vdf_file = steam_root / "steamapps" / "libraryfolders.vdf"

    # Point a library entry to a folder without steamapps
    bad_library_data = {
        "libraryfolders": {
            "0": {
                "path": str(steam_root / "nonexistent_lib")
            }
        }
    }
    with open(vdf_file, "w") as f:
        vdf.dump(bad_library_data, f)

    with patch.object(SteamScanner, "get_steam_root", return_value=steam_root):
        games = SteamScanner.get_installed_games()

    assert list(games) == ["900001"]


def test_get_owned_games_includes_installed_and_uninstalled(mock_steam_structure):
    steam_root = mock_steam_structure["steam_root"]
    userdata_dir = steam_root / "userdata" / "12345678" / "config"
    userdata_dir.mkdir(parents=True, exist_ok=True)

    # Mock localconfig.vdf
    localconfig_file = userdata_dir / "localconfig.vdf"
    localconfig_data = {
        "UserLocalConfigStore": {
            "Software": {
                "Valve": {
                    "Steam": {
                        "apps": {
                            "900004": {
                                "name": "Synthetic VN Delta",
                                "Playtime": "120"
                            }
                        }
                    }
                }
            }
        }
    }
    with open(localconfig_file, "w") as f:
        vdf.dump(localconfig_data, f)

    # Mock appcache/librarycache
    appcache_dir = steam_root / "appcache" / "librarycache"
    appcache_dir.mkdir(parents=True, exist_ok=True)
    (appcache_dir / "900005_header.jpg").touch()
    (appcache_dir / "0_header.jpg").touch()

    with patch.object(SteamScanner, "get_steam_root", return_value=steam_root):
        owned = SteamScanner.get_owned_games()

    # Should contain installed (900001, 900002) and uninstalled (900004, 900005)
    assert "900001" in owned
    assert owned["900001"]["is_installed"] is True

    assert "900002" in owned
    assert owned["900002"]["is_installed"] is True

    assert "900004" in owned
    assert owned["900004"]["name"] == "Synthetic VN Delta"
    assert owned["900004"]["is_installed"] is False

    assert "900005" in owned
    assert owned["900005"]["is_installed"] is False
    assert "0" not in owned


def test_get_owned_games_no_steam_root():
    with patch.object(SteamScanner, "get_steam_root", return_value=None):
        owned = SteamScanner.get_owned_games()
        assert owned == {}


def test_is_dlc_or_addon_filtering(mock_steam_structure):
    steam_root = mock_steam_structure["steam_root"]
    userdata_dir = steam_root / "userdata" / "12345678" / "config"
    userdata_dir.mkdir(parents=True, exist_ok=True)

    localconfig_file = userdata_dir / "localconfig.vdf"
    localconfig_data = {
        "UserLocalConfigStore": {
            "Software": {
                "Valve": {
                    "Steam": {
                        "apps": {
                            "900011": {"name": "Synthetic Base Visual Novel Game"},
                            "900012": {"name": "Synthetic Base Game - Extra Fluffy Edition"},
                            "900013": {"name": "Synthetic Base Game - Soundtrack"},
                            "900014": {"name": "Synthetic Base Game - Artbook"},
                            "900015": {"name": "Synthetic Base Game - DLC"},
                            "900016": {"name": "Synthetic Base Game Season Pass"},
                            "900017": {"name": "Synthetic Base Game (Demo)"},
                            "900018": {"name": "Proton 9.0"}
                        }
                    }
                }
            }
        }
    }
    with open(localconfig_file, "w") as f:
        vdf.dump(localconfig_data, f)

    with patch.object(SteamScanner, "get_steam_root", return_value=steam_root):
        owned = SteamScanner.get_owned_games()

    assert "900011" in owned
    assert "900012" not in owned
    assert "900013" not in owned
    assert "900014" not in owned
    assert "900015" not in owned
    assert "900017" not in owned
    assert "900018" not in owned


@pytest.mark.steam_root_lookup
def test_get_steam_root_flatpak_darwin_and_windows(tmp_path, monkeypatch):
    fake_home = tmp_path / "home_user"
    fake_home.mkdir()
    monkeypatch.setattr(Path, "home", lambda: fake_home)

    # 1. Flatpak Steam path
    flatpak_steam = fake_home / ".var" / "app" / "com.valvesoftware.Steam" / ".local" / "share" / "Steam"
    (flatpak_steam / "steamapps").mkdir(parents=True)
    assert SteamScanner.get_steam_root() == flatpak_steam

    # 2. Darwin path
    darwin_steam = fake_home / "Library" / "Application Support" / "Steam"
    (darwin_steam / "steamapps").mkdir(parents=True)
    with patch("sys.platform", "darwin"):
        assert SteamScanner.get_steam_root() == darwin_steam

    # 3. Windows path with winreg
    win_steam = tmp_path / "ProgramFiles" / "Steam"
    (win_steam / "steamapps").mkdir(parents=True)

    class MockKey:
        def __enter__(self):
            return self
        def __exit__(self, *args):
            pass

    mock_winreg = MagicMock()
    mock_winreg.OpenKey.return_value = MockKey()
    mock_winreg.QueryValueEx.return_value = (str(win_steam), 1)

    with patch("sys.platform", "win32"), patch.dict("sys.modules", {"winreg": mock_winreg}):
        assert SteamScanner.get_steam_root() == win_steam


def test_get_owned_games_store_sections_and_corrupt_files(mock_steam_structure):
    steam_root = mock_steam_structure["steam_root"]
    userdata_dir = steam_root / "userdata" / "123456" / "config"
    userdata_dir.mkdir(parents=True, exist_ok=True)

    localconfig_file = userdata_dir / "localconfig.vdf"
    localconfig_data = {
        "UserLocalConfigStore": {
            "apps": {
                "900031": {},
                "900032": {}
            }
        }
    }
    with open(localconfig_file, "w") as f:
        vdf.dump(localconfig_data, f)

    with patch.object(SteamScanner, "get_steam_root", return_value=steam_root):
        owned = SteamScanner.get_owned_games()
        assert "900031" in owned
        assert "900032" in owned


def test_get_owned_games_ignores_corrupt_files(mock_steam_structure):
    """The case the test above is named for: damaged files hide only what is in them."""
    steam_root = mock_steam_structure["steam_root"]
    config = steam_root / "userdata" / "123456" / "config"
    config.mkdir(parents=True)
    (config / "localconfig.vdf").write_text('"UserLocalConfigStore" { "apps" {', encoding="utf-8")
    (config / "shortcuts.vdf").write_bytes(b"not a shortcuts file")
    (steam_root / "steamapps" / "appmanifest_900041.acf").write_bytes(b"\xff\xfe\x00 damaged")
    other = steam_root / "userdata" / "654321" / "config"
    other.mkdir(parents=True)
    (other / "localconfig.vdf").write_text(
        vdf.dumps({"UserLocalConfigStore": {"apps": {"900042": {}}}}), encoding="utf-8"
    )
    with patch.object(SteamScanner, "get_steam_root", return_value=steam_root):
        assert sorted(SteamScanner.get_owned_games()) == ["900001", "900002", "900042"]


def _add_manifest(library, app_id: str, folder: str, raw_name: bytes, flags: str = "4") -> None:
    (library / "steamapps" / f"appmanifest_{app_id}.acf").write_bytes(
        b'"AppState"\n{\n"appid" "%s"\n"name" "%s"\n"installdir" "%s"\n"StateFlags" "%s"\n}\n'
        % (app_id.encode(), raw_name, folder.encode(), flags.encode())
    )


@pytest.mark.parametrize("raw, name", [("サンプル".encode(), "サンプル"), (b"Sample \xff VN", "Sample \ufffd VN")])
def test_names_are_read_as_utf8_in_every_locale(mock_steam_structure, raw, name):
    """Steam in Game Mode can start VNPM with an ASCII locale."""
    import subprocess
    import sys

    root = mock_steam_structure["steam_root"]
    _add_manifest(root, "900050", "SyntheticVNAlpha", raw)
    code = (
        "import sys; from pathlib import Path; from vnpatchmanager.steam_scanner import SteamScanner; "
        "SteamScanner.get_steam_root = staticmethod(lambda: Path(sys.argv[1])); "
        "print(ascii(SteamScanner.get_installed_games()['900050']['name']))"
    )
    env = {"LC_ALL": "C", "PYTHONUTF8": "0", "PYTHONCOERCECLOCALE": "0", "PATH": "/usr/bin", "HOME": str(root)}
    repo = Path(__file__).resolve().parents[1]
    run = subprocess.run([sys.executable, "-c", code, str(root)], cwd=repo, env=env, capture_output=True, text=True, timeout=30)
    assert run.stdout.strip() == ascii(name), run.stderr


def test_a_manifest_without_its_game_folder_is_not_installed(mock_steam_structure):
    root = mock_steam_structure["steam_root"]
    _add_manifest(root, "900050", "Deleted by hand", b"Gone VN", flags="1026")
    _add_manifest(root, "900051", "Half swapped", b"Swapped VN", flags="odd")
    (root / "steamapps" / "common" / ".Half swapped.vnpm-old").mkdir()
    with patch.object(SteamScanner, "get_steam_root", return_value=root):
        games = SteamScanner.get_installed_games()
    seen = {app_id: (game["is_installed"], game["state_flags"]) for app_id, game in games.items()}
    # A patch that was interrupted between its two renames still has the game to put back.
    assert seen == {"900001": (True, 4), "900002": (True, 4), "900050": (False, 1026), "900051": (True, None)}
