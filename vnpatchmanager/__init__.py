"""VN Patch Manager Package"""

from typing import TYPE_CHECKING

from .config_manager import (
    CONFIG_DIR,
    CONFIG_FILE,
    ConfigManager
)
from .steam_scanner import SteamScanner
from .patch_repository import PatchRepository
from .backup_manager import BackupManager
from .cover_art_manager import CoverArtManager
from .vndb_scanner import VNDBScanner
from .patch_execution import PatchExecutionEngine
from .steamos_helper import SteamOSHelper
from .controller_manager import GamepadControllerManager
from .non_steam_manager import NonSteamManager, calculate_shortcut_appid
from .codec_fixer import CodecFixer
from .version import get_version, APP_NAME
from .cli import main
from .exceptions import (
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
from .types import GameData, PatchAction, PatchData, ScanGameSummary, VNInfo

if TYPE_CHECKING:  # see __getattr__: the window is loaded only when it is asked for
    from .gui import VNPatchManagerApp

__all__ = [
    "CONFIG_DIR",
    "CONFIG_FILE",
    "ConfigManager",
    "SteamScanner",
    "PatchRepository",
    "BackupManager",
    "CoverArtManager",
    "VNDBScanner",
    "PatchExecutionEngine",
    "SteamOSHelper",
    "GamepadControllerManager",
    "NonSteamManager",
    "calculate_shortcut_appid",
    "CodecFixer",
    "VNPatchManagerApp",
    "APP_NAME",
    "APP_VERSION",
    "__version__",
    "get_version",
    "main",
    "VNPatchError",
    "PatchSecurityError",
    "PatchExtractionError",
    "ProtonExecutionError",
    "BackupError",
    "ConfigError",
    "NetworkError",
    "SteamScanError",
    "ShortcutsVdfError",
    "LunaError",
    "GameData",
    "PatchAction",
    "PatchData",
    "ScanGameSummary",
    "VNInfo",
]


# Looked up on first use: working out the version runs git.
APP_VERSION: str
__version__: str


def __getattr__(name: str):
    if name in ("APP_VERSION", "__version__"):
        return get_version()
    if name == "VNPatchManagerApp":
        from .gui import VNPatchManagerApp
        return VNPatchManagerApp
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

