"""Turns the output of 7z, innoextract and Proton into a short reason for a message."""

import re

_LIMIT = 200
_NOISE = re.compile(
    r"^(errors?:|(sub items|archives with|open) errors: \d+|done with \d+ (error|warning)s?.*)$"  # counts and headings
    r"|\b(fixme|warn|trace):|^(wineserver|esync|fsync|ntsync)\b",  # chatter of Wine
    re.I,
)
_UNIX_FOLDERS = re.compile(r"(?<![\w.:/])/(?:[^/\s'\":]+/)*")
_WINDOWS_FOLDERS = re.compile(r"\b[A-Za-z]:\\+(?:[^\\\s'\":]+\\+)*")


def without_paths(text: str) -> str:
    """``text`` with only the last name of each absolute path: the folders are of no use in a message,
    and hold the name of the user."""
    return _UNIX_FOLDERS.sub("", _WINDOWS_FOLDERS.sub("", text))


def reason(stdout: str, stderr: str) -> str:
    """The last line that says what went wrong, or ``""``."""
    for output in (stderr, stdout):
        lines = [re.sub(r"\x1b\[[0-9;]*m", "", line).strip() for line in str(output or "").splitlines()]
        useful = [line for line in lines if line and not _NOISE.search(line)]
        if useful:
            text = without_paths(useful[-1])
            return text if len(text) <= _LIMIT else text[:_LIMIT - 1] + "…"
    return ""
