"""Which visual novels the library shows: Japanese ones, Western ones, both together, or each in a library of its own.

VNDB knows the language a novel was written in. That stands for where it comes from here. It says
nothing about how the novel looks: "Doki Doki Literature Club!" was written in English.
"""

from typing import Any, Mapping, Optional

LIBRARIES_KEY = "libraries"
TOGETHER, ONLY_JAPANESE, ONLY_WESTERN, SEPARATE = "together", "only_japanese", "only_western", "separate"

# The library that was open last, for SEPARATE.
OPEN_LIBRARY_KEY = "open_library"
JAPANESE, WESTERN, OTHER = LIBRARIES = ("japanese", "western", "other")
LABELS = {JAPANESE: "Japanese", WESTERN: "Western", OTHER: "Other"}

# VNDB's codes for English and the other languages of Europe.
_WESTERN = frozenset(
    "be bg bs ca cs da de el en es eu fi fr ga gd gl hr hu it la lt lv mk nl no pl pt-br pt-pt ro ru sk sl sr sv uk".split()
)


def origin_of(language: Optional[str]) -> Optional[str]:
    """The library for a novel written in this language, or None when nobody knows the language."""
    if not language:
        return None
    return JAPANESE if language == "ja" else WESTERN if language in _WESTERN else OTHER


def chosen(config: Mapping[str, Any]) -> str:
    """The setting. Anything unknown in the file means that all are shown together."""
    value = config.get(LIBRARIES_KEY)
    return value if value in (ONLY_JAPANESE, ONLY_WESTERN, SEPARATE) else TOGETHER


def open_library(config: Mapping[str, Any]) -> str:
    """The one of the separate libraries that was open last."""
    value = config.get(OPEN_LIBRARY_KEY)
    return value if value in LIBRARIES else JAPANESE


def shown(choice: str, library: str, origin: Optional[str]) -> bool:
    """Whether a novel is in the library now.

    One of unknown origin is never left out without a word: it stays with the
    setting for one kind only, and is among the others when they are separate.
    """
    if choice == SEPARATE:
        return (origin or OTHER) == library
    if choice == TOGETHER or origin is None:
        return True
    return origin == (JAPANESE if choice == ONLY_JAPANESE else WESTERN)
