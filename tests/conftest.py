import json
import sys
from types import SimpleNamespace

import pytest
import vdf
import furokuya

from tests import _display

# Autouse isolation from the real home, Furokuya config, caches and Steam install.
from tests._isolation import register_markers, furokuya_isolation  # noqa: F401


def pytest_configure(config):
    register_markers(config)
    server = _display.start()
    config.add_cleanup(lambda: _display.stop(server))


_interpreters = []  # the Tcl interpreter of every window that may still be in use


def _reference_counts(items):
    return [sys.getrefcount(item) for item in items]


def _let_go_of_unused_interpreters():
    """Tcl aborts the whole process when an interpreter is freed by another thread than the one that made it."""
    (unused,) = _reference_counts([object()])
    _interpreters[:] = [tk for tk, count in zip(_interpreters, _reference_counts(_interpreters)) if count > unused]


@pytest.fixture(autouse=True)
def collect_garbage_after_tk_destroy(monkeypatch):
    """Finalise leftover Tk fonts and variables on this thread, and right after a root is destroyed.

    A finaliser that runs in a worker thread asks Tk's main loop to do it. The tests
    have none, so it waits a second for each font, and the worker is late for the test.
    That is why nothing is collected by itself while a test has a window. It covers
    every GUI fixture and every inline destroy().

    Some windows outlive their test, for example in the traceback of an exception that
    is a test's parameter. A later test may collect those in one of its threads, so
    their finalisers do nothing there. The interpreter takes its variables with it,
    and ``_interpreters`` keeps that one until it can go on this thread.
    """
    import gc
    import threading
    import tkinter
    import tkinter.font

    from PIL import ImageTk

    from tests._window import forget_in_customtkinter

    original_init = tkinter.Tk.__init__
    original = tkinter.Tk.destroy
    destroyed = []

    def destroy_and_note(self):
        try:
            original(self)
        finally:
            destroyed.append(True)
            forget_in_customtkinter(self)

    def init_without_collections(self, *args, **kwargs):
        gc.disable()
        original_init(self, *args, **kwargs)
        _interpreters.append(self.tk)

    monkeypatch.setattr(tkinter.Tk, "__init__", init_without_collections)
    monkeypatch.setattr(tkinter.Tk, "destroy", destroy_and_note)

    def on_the_main_thread(finalise):
        return lambda self: finalise(self) if threading.current_thread() is threading.main_thread() else None

    for kind in (tkinter.Variable, tkinter.Image, tkinter.font.Font, ImageTk.PhotoImage, ImageTk.BitmapImage):
        monkeypatch.setattr(kind, "__del__", on_the_main_thread(kind.__del__))
    if sys.version_info < (3, 11):
        # As in Python 3.11: a destroyed window takes its bindings for "all" with it. Before, they kept it in memory.
        monkeypatch.setattr(
            tkinter.Misc, "bind_all",
            lambda self, sequence=None, func=None, add=None: self._root()._bind(("bind", "all"), sequence, func, add, True),
        )
    yield
    if destroyed:
        # After the test and its fixtures dropped their references.
        gc.collect()
        _let_go_of_unused_interpreters()
    gc.enable()


@pytest.fixture(autouse=True)
def vndb_details(monkeypatch):
    """The page of a game asks VNDB about it when it is opened. Here it gets no answer.

    ``test_vndb_details.py``, which tests that, has a fixture of its own with this name.
    """
    from furokuya.vndb_scanner import VNDBScanner

    monkeypatch.setattr(VNDBScanner, "load_details", lambda self, vn_id: None)
    monkeypatch.setattr(VNDBScanner, "novels_with", lambda self, ids: [])
    monkeypatch.setattr(VNDBScanner, "search_novels", lambda self, text: None)


@pytest.fixture(autouse=True)
def smb_scandir_of_the_fake_share(monkeypatch):
    """``smbclient.scandir`` made of ``listdir`` and ``stat``, which the tests replace.

    An entry without an answer of ``stat`` is a folder, as in a real listing.
    """
    import smbclient

    def scandir(path):
        for name in smbclient.listdir(path):
            try:
                is_dir = bool(smbclient.stat(rf"{path}\{name}").st_mode & 0o040000)
            except OSError:
                is_dir = True
            info = SimpleNamespace(file_attributes=0x10 if is_dir else 0x20, ea_size=0)
            yield SimpleNamespace(name=name, smb_info=info)

    monkeypatch.setattr(smbclient, "scandir", scandir)


@pytest.fixture
def temp_config_dir(tmp_path, monkeypatch):
    """Overrides CONFIG_DIR and CONFIG_FILE in furokuya with a temporary folder."""
    cfg_dir = tmp_path / ".config" / "furokuya"
    cfg_file = cfg_dir / "config.json"
    monkeypatch.setattr(furokuya, "CONFIG_DIR", cfg_dir)
    monkeypatch.setattr(furokuya, "CONFIG_FILE", cfg_file)
    return cfg_dir, cfg_file


@pytest.fixture
def mock_steam_structure(tmp_path):
    """
    Creates a realistic Steam directory structure with multiple libraries,
    installed games, Proton installations, and compatdata Wineprefixes.
    """
    steam_root = tmp_path / "Steam"
    steam_root_steamapps = steam_root / "steamapps"
    steam_root_steamapps.mkdir(parents=True, exist_ok=True)

    secondary_library = tmp_path / "SecondaryLibrary"
    secondary_steamapps = secondary_library / "steamapps"
    secondary_steamapps.mkdir(parents=True, exist_ok=True)

    # 1. Setup libraryfolders.vdf
    library_folders_data = {
        "libraryfolders": {
            "0": {
                "path": str(steam_root),
                "label": "",
                "contentid": "0",
                "totalsize": "0",
                "apps": {
                    "900001": "1000000"
                }
            },
            "1": {
                "path": str(secondary_library),
                "label": "SDCard",
                "contentid": "1",
                "totalsize": "0",
                "apps": {
                    "900002": "2000000"
                }
            }
        }
    }

    vdf_file = steam_root_steamapps / "libraryfolders.vdf"
    with open(vdf_file, "w") as f:
        vdf.dump(library_folders_data, f)

    # 2. Setup game in Primary Library (AppID 900001: Synthetic VN Alpha)
    game1_common = steam_root_steamapps / "common" / "SyntheticVNAlpha"
    game1_common.mkdir(parents=True, exist_ok=True)
    with open(game1_common / "game.exe", "w") as f:
        f.write("dummy game executable")

    acf1_data = {
        "AppState": {
            "appid": "900001",
            "Universe": "1",
            "name": "Synthetic VN Alpha",
            "installdir": "SyntheticVNAlpha",
            "StateFlags": "4"
        }
    }
    with open(steam_root_steamapps / "appmanifest_900001.acf", "w") as f:
        vdf.dump(acf1_data, f)

    # Setup Proton installations in primary library
    proton8_dir = steam_root_steamapps / "common" / "Proton 8.0"
    proton8_dir.mkdir(parents=True, exist_ok=True)
    proton8_bin = proton8_dir / "proton"
    proton8_bin.write_text("#!/bin/sh\nexit 0\n")
    proton8_bin.chmod(0o755)

    proton9_dir = steam_root_steamapps / "common" / "Proton 9.0"
    proton9_dir.mkdir(parents=True, exist_ok=True)
    proton9_bin = proton9_dir / "proton"
    proton9_bin.write_text("#!/bin/sh\nexit 0\n")
    proton9_bin.chmod(0o755)

    # Setup compatdata for game 1
    compatdata1 = steam_root_steamapps / "compatdata" / "900001" / "pfx"
    compatdata1.mkdir(parents=True, exist_ok=True)

    # 3. Setup game in Secondary Library (AppID 900002: Synthetic VN Beta)
    game2_common = secondary_steamapps / "common" / "SyntheticVNBeta"
    game2_common.mkdir(parents=True, exist_ok=True)
    with open(game2_common / "game.exe", "w") as f:
        f.write("dummy beta executable")

    acf2_data = {
        "AppState": {
            "appid": "900002",
            "Universe": "1",
            "name": "Synthetic VN Beta",
            "installdir": "SyntheticVNBeta",
            "StateFlags": "4"
        }
    }
    with open(secondary_steamapps / "appmanifest_900002.acf", "w") as f:
        vdf.dump(acf2_data, f)

    # Setup compatdata for game 2
    compatdata2 = secondary_steamapps / "compatdata" / "900002" / "pfx"
    compatdata2.mkdir(parents=True, exist_ok=True)

    return {
        "steam_root": steam_root,
        "secondary_library": secondary_library,
        "game1": {
            "appid": "900001",
            "name": "Synthetic VN Alpha",
            "path": game1_common,
            "library_path": steam_root,
            "compatdata": compatdata1.parent
        },
        "game2": {
            "appid": "900002",
            "name": "Synthetic VN Beta",
            "path": game2_common,
            "library_path": secondary_library,
            "compatdata": compatdata2.parent
        },
        "proton8_bin": proton8_bin,
        "proton9_bin": proton9_bin
    }


@pytest.fixture
def mock_patch_repo(tmp_path):
    """
    Creates a patch repository with mock patch folders and patch.json definitions.
    """
    repo_dir = tmp_path / "patches"
    repo_dir.mkdir(parents=True, exist_ok=True)

    # Patch 1: Copy file patch for AppID 900001
    patch1_dir = repo_dir / "synthetic_alpha_patch"
    patch1_dir.mkdir(parents=True, exist_ok=True)

    patch1_file = patch1_dir / "update.xp3"
    patch1_file.write_text("patch content xp3")

    patch1_subdir = patch1_dir / "data"
    patch1_subdir.mkdir(parents=True, exist_ok=True)
    (patch1_subdir / "extra.bin").write_text("extra binary content")

    patch1_manifest = {
        "steam_app_id": 900001,
        "title": "Synthetic VN Alpha English Patch",
        "actions": [
            {
                "type": "copy_file",
                "source": "update.xp3",
                "destination": "{game_dir}/update.xp3"
            },
            {
                "type": "copy_file",
                "source": "data",
                "destination": "{game_dir}/data"
            }
        ]
    }
    with open(patch1_dir / "patch.json", "w") as f:
        json.dump(patch1_manifest, f)

    # Patch 2: Inno setup patch for AppID 900002
    patch2_dir = repo_dir / "synthetic_beta_patch"
    patch2_dir.mkdir(parents=True, exist_ok=True)
    patch2_exe = patch2_dir / "setup_patch.exe"
    patch2_exe.write_text("inno setup payload")

    patch2_manifest = {
        "steam_app_id": 900002,
        "title": "Synthetic VN Beta Voice & HD Patch",
        "actions": [
            {
                "type": "extract_inno_setup",
                "source": "setup_patch.exe",
                "destination": "{game_dir}"
            }
        ]
    }
    with open(patch2_dir / "patch.json", "w") as f:
        json.dump(patch2_manifest, f)

    # Patch 3: Proton Executable patch for AppID 900003 (not installed)
    patch3_dir = repo_dir / "synthetic_gamma_patch"
    patch3_dir.mkdir(parents=True, exist_ok=True)
    patch3_exe = patch3_dir / "patch_installer.exe"
    patch3_exe.write_text("windows installer payload")

    patch3_manifest = {
        "steam_app_id": 900003,
        "title": "Synthetic VN Gamma Patch",
        "actions": [
            {
                "type": "run_proton_executable",
                "source": "patch_installer.exe",
                "args": ["/SILENT", "/DIR={game_dir_win}"]
            }
        ]
    }
    with open(patch3_dir / "patch.json", "w") as f:
        json.dump(patch3_manifest, f)

    return {
        "repo_dir": repo_dir,
        "patch1_dir": patch1_dir,
        "patch2_dir": patch2_dir,
        "patch3_dir": patch3_dir,
        "patch1_manifest": patch1_manifest,
        "patch2_manifest": patch2_manifest,
        "patch3_manifest": patch3_manifest
    }


@pytest.fixture
def steam_question_answered(monkeypatch):
    """The user was asked before whether Furokuya may change Steam while it runs (connection_question.py)."""
    from furokuya.gui import connection_question

    monkeypatch.setattr(connection_question, "before_change", lambda _app, go, **_kw: go())
