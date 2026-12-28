"""The names VNDB has for a visual novel, and which of them a game gets when the user picks none."""

from __future__ import annotations

import re
from typing import Any, List, Mapping, NamedTuple, Sequence

TITLES_KEY = "titles"
ENGLISH, ROMANIZED, ORIGINAL = CHOICES = ("english", "romanized", "original")

ALIAS = "Alias"
_LANGUAGES = {
    "ar": "Arabic", "ca": "Catalan", "cs": "Czech", "de": "German", "en": "English", "es": "Spanish", "fi": "Finnish",
    "fr": "French", "hu": "Hungarian", "id": "Indonesian", "it": "Italian", "ja": "Japanese", "ko": "Korean", "nl": "Dutch",
    "pl": "Polish", "pt-br": "Portuguese (Brazil)", "pt-pt": "Portuguese (Portugal)", "ro": "Romanian", "ru": "Russian",
    "sv": "Swedish", "th": "Thai", "tr": "Turkish", "uk": "Ukrainian", "vi": "Vietnamese", "zh": "Chinese",
    "zh-Hans": "Chinese (simplified)", "zh-Hant": "Chinese (traditional)",
}


class Name(NamedTuple):
    text: str
    kind: str  # for the user: a language, or an alias


def letters(name: str) -> str:
    return re.sub(r"[\W_]+", "", name.casefold())


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def names_of(row: Mapping[str, Any]) -> List[Name]:
    """The names in one answer of VNDB, each once: English ones, the main title, the original one, aliases, and the rest."""
    main, original = _text(row.get("title")), _text(row.get("alttitle"))
    own = _LANGUAGES.get(str(row.get("olang")), "Original")
    listed = row.get("titles")
    rows = [title for title in listed if isinstance(title, dict)] if isinstance(listed, list) else []
    english = sorted((title for title in rows if title.get("lang") == "en"), key=lambda title: not title.get("official"))
    aliases = row.get("aliases")
    names = [
        *(Name(_text(title.get("title")), _LANGUAGES["en"]) for title in english),
        Name(main, f"{own}, in Latin letters" if original and original != main else own),
        Name(original, own),
        *(Name(_text(alias), ALIAS) for alias in (aliases if isinstance(aliases, list) else [])),
        *(Name(_text(title.get("title")), _LANGUAGES.get(str(title.get("lang")), str(title.get("lang")))) for title in rows),
    ]
    first: dict[str, Name] = {}
    for name in names:
        if name.text:
            first.setdefault(name.text, name)
    return list(first.values())


def plain_names(record: Mapping[str, Any]) -> List[Name]:
    """The same from what Furokuya has stored, which does not say the languages."""
    others = record.get("other_titles")
    texts = [record.get("vn_title"), *(others if isinstance(others, list) else [])]
    return [Name(text, "") for text in dict.fromkeys(filter(None, map(_text, texts)))]


def chosen(config: Mapping[str, Any]) -> str:
    value = config.get(TITLES_KEY)
    return value if value in CHOICES else ENGLISH


def preferred(names: Sequence[Name], main: str, original: str, choice: str) -> str:
    """The title for a game by the setting. The main title of VNDB when there is none of that kind."""
    if choice == ORIGINAL:
        return original or main
    if choice == ROMANIZED:
        return main
    return next((name.text for name in names if name.kind == _LANGUAGES["en"]), main)


def found_by(names: Sequence[Name], asked: str) -> str:
    """The name that the user searched for: the very name, or else the first that has it in it."""
    wanted = letters(asked)
    if not wanted:
        return ""
    same = (name.text for name in names if letters(name.text) == wanted)
    return next(same, "") or next((name.text for name in names if wanted in letters(name.text)), "")
