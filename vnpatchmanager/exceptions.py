class VNPatchError(Exception):
    """Base exception class for VNPM errors."""
    pass

class PatchSecurityError(VNPatchError):
    """Raised when a security violation (e.g., path traversal) is detected during extraction."""
    pass

class PatchExtractionError(VNPatchError):
    """Raised when extracting an archive or installer fails."""
    pass

class PatchCopyError(PatchExtractionError, OSError):
    """Raised when a file of a patch cannot be copied from the patch folder or the SMB share."""
    pass

class ProtonExecutionError(VNPatchError):
    """Raised when executing a Windows executable via Proton fails."""
    pass

class BackupError(VNPatchError):
    """Raised when backup creation, verification, or restoration fails."""
    pass

class BackupBuildMismatchError(BackupError):
    """The backup was taken from an older Steam build than the one installed.

    Restoring it would put old files over the updated game. ``backup_build`` and
    ``installed_build`` hold the two Steam build ids.
    """

    def __init__(self, message: str, backup_build: str, installed_build: str) -> None:
        super().__init__(message)
        self.backup_build = backup_build
        self.installed_build = installed_build

class GameRunningError(VNPatchError):
    """The game, or another program in its folder, is running. Nothing was changed.

    ``programs`` holds the names of the programs found.
    """

    def __init__(self, message: str, programs: list) -> None:
        super().__init__(message)
        self.programs = programs

class ConfigError(VNPatchError):
    """Raised when loading or saving configuration fails."""
    pass

class NetworkError(VNPatchError):
    """Raised when external network requests (VNDB, SteamGridDB, SMB) fail."""
    pass

class PatchSourceError(NetworkError):
    """The SMB share of the patches cannot be used. The message is for the user.

    ``reason`` is a reason of ``scan_status``.
    """

    def __init__(self, message: str, reason: str) -> None:
        super().__init__(message)
        self.reason = reason

class SteamScanError(VNPatchError):
    """Raised when discovering or parsing Steam libraries and shortcuts fails."""

class SteamFileError(VNPatchError):
    """A Steam config file could not be changed safely; it was left as it was."""
    pass

class SteamRunningError(SteamFileError):
    """Steam was started before the changed file was in place, so nothing was written."""
    pass

class ShortcutsVdfError(SteamFileError):
    """Existing shortcuts.vdf could not be parsed; the file was not modified."""
    pass

class LunaError(VNPatchError):
    """Raised when optional LunaTranslator install, launch, or Steam launch-option work fails."""
    pass


