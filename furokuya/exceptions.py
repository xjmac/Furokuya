class FurokuyaError(Exception):
    """Base exception class for Furokuya errors."""
    pass

class PatchSecurityError(FurokuyaError):
    """Raised when a security violation (e.g., path traversal) is detected during extraction."""
    pass

class PatchExtractionError(FurokuyaError):
    """Raised when extracting an archive or installer fails."""
    pass

class PatchCopyError(PatchExtractionError, OSError):
    """Raised when a file of a patch cannot be copied from the patch folder or the SMB share."""
    pass

class ProtonExecutionError(FurokuyaError):
    """Raised when executing a Windows executable via Proton fails."""
    pass

class BackupError(FurokuyaError):
    """Raised when backup creation, verification, or restoration fails."""
    pass

class BackupDamagedError(BackupError):
    """The backup is there but cannot be used. Nothing was changed."""
    pass

class BackupUnreadableError(BackupError):
    """It cannot be told whether there is a backup, because its folder cannot be read. Nothing was changed."""
    pass

class BackupBuildMismatchError(BackupError):
    """The backup was taken from an older Steam build than the one installed.

    Restoring it would put old files over the updated game. ``backup_build`` and
    ``installed_build`` hold the two Steam build ids. ``can_overrule`` is False for a
    light backup: with only some of the older files the game would be a mix of both.
    """

    def __init__(self, message: str, backup_build: str, installed_build: str, can_overrule: bool = True) -> None:
        super().__init__(message)
        self.can_overrule = can_overrule
        self.backup_build = backup_build
        self.installed_build = installed_build

class GameRunningError(FurokuyaError):
    """The game, or another program in its folder, is running. Nothing was changed.

    ``programs`` holds the names of the programs found.
    """

    def __init__(self, message: str, programs: list) -> None:
        super().__init__(message)
        self.programs = programs

class NotASteamGameError(FurokuyaError):
    """Steam cannot restore a game that is not from Steam. Nothing was changed."""
    pass

class SteamBusyError(FurokuyaError):
    """Steam is updating or checking the game right now. Nothing was changed."""
    pass

class SteamUpdateUnfinishedError(FurokuyaError):
    """Steam has not finished installing or updating the game. Nothing was changed; the user may go on anyway."""
    pass

class NotEnoughSpaceError(FurokuyaError):
    """A patch or restore needs more free space than there is. Nothing was changed.

    ``drives`` lists the drives that are too full: ``drive`` (which one), and
    ``needed`` and ``free`` in bytes.
    """

    def __init__(self, message: str, drives: list) -> None:
        super().__init__(message)
        self.drives = drives

class ConfigError(FurokuyaError):
    """Raised when loading or saving configuration fails."""
    pass

class NetworkError(FurokuyaError):
    """Raised when external network requests (VNDB, SteamGridDB, SMB) fail."""
    pass

class PatchSourceError(NetworkError):
    """The SMB share of the patches cannot be used. The message is for the user.

    ``reason`` is a reason of ``scan_status``.
    """

    def __init__(self, message: str, reason: str) -> None:
        super().__init__(message)
        self.reason = reason

class SteamScanError(FurokuyaError):
    """Raised when discovering or parsing Steam libraries and shortcuts fails."""

class SteamFileError(FurokuyaError):
    """A Steam config file could not be changed safely; it was left as it was."""
    pass

class SteamRunningError(SteamFileError):
    """Steam was started before the changed file was in place, so nothing was written."""
    pass

class ShortcutsVdfError(SteamFileError):
    """Existing shortcuts.vdf could not be parsed; the file was not modified."""
    pass

class SteamStartError(FurokuyaError):
    """Steam could not be asked to start a game. The message is for the user."""
    pass

class SteamLiveError(FurokuyaError):
    """The running Steam did not add a game. It can still be added the way that needs Steam to be closed."""
    pass

class LunaError(FurokuyaError):
    """Raised when optional LunaTranslator install, launch, or Steam launch-option work fails."""
    pass


