"""Executable entrypoint for python -m vnpatchmanager"""
import sys
from .cli import main as cli_main


def __getattr__(name: str):
    if name == "VNPatchManagerApp":
        from .gui import VNPatchManagerApp
        return VNPatchManagerApp
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def main():
    # Every launch goes through the CLI router, so the installed launcher and
    # the Steam shortcut (no arguments) get logging and the Dark theme too.
    cli_main(sys.argv[1:])


if __name__ == "__main__":
    main()



