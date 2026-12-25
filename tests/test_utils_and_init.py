import pytest
from pathlib import Path
from typing import Dict, List, get_type_hints
import vnpatchmanager
from vnpatchmanager.ipc_service import VNPMService
from vnpatchmanager.patch_execution import PatchExecutionEngine
from vnpatchmanager.types import GameData, PatchAction, PatchData, ScanGameSummary
from vnpatchmanager.utils import find_database_file
from vnpatchmanager.exceptions import (
    VNPatchError,
    PatchSecurityError,
    PatchExtractionError,
    ProtonExecutionError,
    BackupError,
    ConfigError,
    NetworkError,
    SteamScanError,
    ShortcutsVdfError,
    LunaError,
)


def test_find_database_file_explicit(tmp_path):
    explicit = tmp_path / "custom_db.json"
    explicit.write_text("{}")
    found = find_database_file(explicit)
    assert found == explicit


def test_find_database_file_fallback(tmp_path):
    nonexistent = tmp_path / "missing.json"
    found = find_database_file(nonexistent)
    assert isinstance(found, Path)
    # Not the missing file, but the list that comes with VNPM.
    assert found == Path(__file__).resolve().parents[1] / "vndb_steam_database.json"
    assert found.is_file()


def test_shipped_package_never_imports_unittest():
    """Production code has no test-only branches such as is_mocked (A4-M1)."""
    import ast

    import vnpatchmanager.utils as utils

    assert not hasattr(utils, "is_mocked")
    package_dir = Path(vnpatchmanager.__file__).resolve().parent
    offenders = []
    for source in sorted(package_dir.rglob("*.py")):
        tree = ast.parse(source.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            names = []
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
                names = [node.module]
            if any(n == "unittest" or n.startswith("unittest.") for n in names):
                offenders.append(f"{source.relative_to(package_dir)}:{node.lineno}")
    assert offenders == []


def test_exception_hierarchy():
    for exc_cls in [
        PatchSecurityError,
        PatchExtractionError,
        ProtonExecutionError,
        BackupError,
        ConfigError,
        NetworkError,
        SteamScanError,
        ShortcutsVdfError,
        LunaError,
    ]:
        err = exc_cls("Test error")
        assert isinstance(err, VNPatchError)
        assert isinstance(err, Exception)
        assert str(err) == "Test error"


def test_boundary_typed_dicts():
    apply_hints = get_type_hints(PatchExecutionEngine.apply_patch)
    assert apply_hints["game_data"] is GameData
    assert apply_hints["patch_data"] is PatchData

    scan_hints = get_type_hints(VNPMService.scan_games)
    assert scan_hints["return"] == Dict[str, ScanGameSummary]

    assert get_type_hints(PatchAction)["args"] == List[str]
    assert vnpatchmanager.ScanGameSummary is ScanGameSummary
    assert vnpatchmanager.PatchAction is PatchAction


def test_init_lazy_getattr():
    # VNPatchManagerApp loads via __getattr__
    app_cls = getattr(vnpatchmanager, "VNPatchManagerApp")
    assert app_cls.__name__ == "VNPatchManagerApp"

    # Nonexistent attribute raises AttributeError
    with pytest.raises(AttributeError):
        getattr(vnpatchmanager, "NonExistentAttribute")
