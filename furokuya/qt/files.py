"""Pictures and fonts.

They still live under ``furokuya/gui``. Every read goes through
``package_file``, so moving them later is one change.
"""

from pathlib import Path


def package_file(*parts: str) -> Path:
    """The path of a picture or a font that still lives in the old window's folder."""
    return Path(__file__).resolve().parents[1].joinpath("gui", *parts)
