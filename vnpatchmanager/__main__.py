"""Executable entrypoint for python -m vnpatchmanager"""
import os
import sys
from pathlib import Path

from .cli import main as cli_main


def __getattr__(name: str):
    if name == "VNPatchManagerApp":
        from .gui import VNPatchManagerApp
        return VNPatchManagerApp
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def _return_to_start_folder() -> None:
    """Go back to the folder ``vnpm`` was called in, where the file names on its command line belong.

    The installed launcher starts Python in the install folder, because Python
    would otherwise import from the user's folder first. By now that is over.
    """
    folder = os.environ.pop("VNPM_START_DIR", None)
    if not folder:
        return
    for place in (folder, Path.home()):  # the first one may be deleted or not mounted any more
        try:
            os.chdir(place)
        except OSError:
            continue
        os.environ["PWD"] = os.getcwd()
        return


def main():
    _return_to_start_folder()
    # Every launch goes through the CLI router, so the installed launcher and
    # the Steam shortcut (no arguments) get logging and the Dark theme too.
    cli_main(sys.argv[1:])


if __name__ == "__main__":
    main()
