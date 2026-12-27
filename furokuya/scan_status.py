"""How the last look into the patch folder ended, and why, in words for the user."""

import errno
import socket
from dataclasses import dataclass
from typing import Any, Dict, Tuple

from .exceptions import PatchSourceError

NOT_SCANNED = "not_scanned"
NOT_CONFIGURED = "not_configured"
COMPLETE = "complete"
PARTIAL = "partial"  # some folders were not read; what was known about them is kept
FAILED = "failed"  # nothing was read; what was known is kept

Problem = Tuple[str, str]  # (reason, sentence)


@dataclass(frozen=True)
class ScanStatus:
    """The result of a scan. ``reason`` is for programs and ``message`` for people."""

    state: str = NOT_SCANNED
    reason: str = ""
    message: str = ""
    folder: str = ""
    warnings: Tuple[str, ...] = ()  # what the user can put right in the patch folder

    @property
    def failed(self) -> bool:
        return self.state == FAILED

    def as_dict(self) -> Dict[str, Any]:
        return {
            "state": self.state,
            "reason": self.reason,
            "message": self.message,
            "folder": self.folder,
            "warnings": list(self.warnings),
        }


def folder_problem(exc: OSError, folder: str) -> Problem:
    """Why a folder could not be listed."""
    status = getattr(exc, "ntstatus", None)
    if exc.errno == errno.ENOENT or status == 0xC000000F:  # STATUS_NO_SUCH_FILE
        return "folder_missing", f"The patch folder {folder} was not found."
    if exc.errno == errno.ENOTDIR:
        return "not_a_folder", f"{folder} is not a folder."
    if exc.errno in (errno.EACCES, errno.EPERM) or status == 0xC0000022:
        return "not_readable", f"Furokuya may not read the patch folder {folder}."
    if status in _SHARE_MISSING:
        return "share_missing", f"The server has no share for {folder}."
    return "not_readable", f"The patch folder {folder} could not be read: {exc.strerror or exc}."


# STATUS_BAD_NETWORK_NAME, STATUS_BAD_NETWORK_PATH, STATUS_NETWORK_NAME_DELETED
_SHARE_MISSING = {0xC00000CC, 0xC00000BE, 0xC00000C9}
# The login or the account: wrong password, restriction, hours, workstation, expired,
# disabled, no such user or logon type, account expired, must change, locked out.
_LOGIN_REFUSED = {
    0xC000006A, 0xC000006D, 0xC000006E, 0xC000006F, 0xC0000070, 0xC0000071, 0xC0000072,
    0xC0000064, 0xC000015B, 0xC0000193, 0xC0000224, 0xC0000234,
}


def smb_problem(exc: BaseException, server: str, folder: str, connected: bool) -> Problem:
    """Why a share could not be used. ``connected`` is False while Furokuya still logs in."""
    if isinstance(exc, PatchSourceError):
        return exc.reason, str(exc)
    status = getattr(exc, "ntstatus", getattr(exc, "status", None))
    if isinstance(exc, ValueError) and isinstance(exc.__cause__, OSError):
        exc = exc.__cause__  # how smbprotocol passes on a failed connect
    if status in _SHARE_MISSING:
        return "share_missing", f"The SMB server {server} has no share for {folder}."
    if not connected and status is None and "as a guest" in str(exc):
        return "login_refused", (
            f"The SMB server {server} does not know this username and offers only a guest login. "
            "Check the username and password, or turn on Guest login in Settings."
        )
    if not connected and (
        status in _LOGIN_REFUSED or status == 0xC0000022 or type(exc).__name__ == "SMBAuthenticationError"
    ):
        return "login_refused", f"The SMB server {server} refused the login. Check the username and password."
    if status == 0xC0000022:
        return "not_readable", f"This login may not read {folder}."
    if isinstance(exc, socket.gaierror):
        return "server_unreachable", f"There is no SMB server called {server} in this network."
    if isinstance(exc, OSError):
        return "server_unreachable", f"The SMB server {server} is not reachable. Check that it is on."
    if type(exc).__name__ == "SMBConnectionClosed":
        return "connection_lost", f"The connection to the SMB server {server} was lost."
    return "connection_failed", f"The SMB server {server} could not be used: {exc}"
