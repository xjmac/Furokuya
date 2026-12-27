"""Reads ``patch.json``. Anyone can write one, so nothing in it is taken for granted."""

import codecs
import json
from typing import Any, Dict, Optional, Union

# Far more than any patch needs.
MAX_MANIFEST_BYTES = 1024 * 1024
_LARGEST_APP_ID = 0xFFFFFFFF
_STEP_TEXTS = ("type", "source", "destination", "target", "source_dir")


class ManifestError(ValueError):
    """What is wrong with a ``patch.json``, for the user.

    ``guess`` is True when the file does not even say which game it is for: the
    folder can then be treated like one without a ``patch.json``. When only its
    steps are wrong, Furokuya must not make up others.
    """

    def __init__(self, message: str, guess: bool = True) -> None:
        super().__init__(message)
        self.guess = guess


def _is_text(value: Any) -> bool:
    if not isinstance(value, str) or "\0" in value:
        return False
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:  # half of a character pair, no file can have that name
        return False
    return True


def _app_id(value: Any) -> Optional[Union[int, str]]:
    """The id as the file has it, text without spaces around it. None when it is not a positive whole number."""
    if isinstance(value, str):
        value = value.strip()
        number = int(value) if value.isascii() and value.isdigit() and len(value) <= 10 else 0
    elif isinstance(value, int) and not isinstance(value, bool):
        number = value
    else:
        return None
    return value if 0 < number <= _LARGEST_APP_ID else None


def _step_problem(step: Any) -> str:
    if not isinstance(step, dict):
        return "is not an object in { }"
    for key in _STEP_TEXTS:
        if key in step and not _is_text(step[key]):
            return f'has a "{key}" that is not text'
    args = step.get("args", [])
    if not isinstance(args, list) or not all(map(_is_text, args)):
        return 'has "args" that are not a list of texts'
    return ""


def parse_manifest(raw: bytes) -> Dict[str, Any]:
    """The checked content of a ``patch.json``. Raises ``ManifestError``."""
    if len(raw) > MAX_MANIFEST_BYTES:
        raise ManifestError("it is larger than 1 MB")
    wide = raw.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE))
    try:
        data = json.loads(raw.decode("utf-16" if wide else "utf-8-sig"))
    except UnicodeDecodeError:
        raise ManifestError("it is not saved as UTF-8 text") from None
    except RecursionError:
        raise ManifestError("it is nested too deeply") from None
    except ValueError as exc:
        raise ManifestError(f"it is not valid JSON ({exc})") from None
    if not isinstance(data, dict):
        raise ManifestError("it is not a JSON object in { }")

    if data.get("steam_app_id") is None:
        raise ManifestError("it has no steam_app_id")
    app_id = _app_id(data["steam_app_id"])
    if app_id is None:
        raise ManifestError("its steam_app_id is not a positive whole number")
    data["steam_app_id"] = app_id

    for key in ("title", "game_name"):
        if data.get(key, "") is None:
            del data[key]
        elif key in data and not _is_text(data[key]):
            raise ManifestError(f"its {key} is not text", guess=False)
    actions = data.get("actions", [])
    if not isinstance(actions, list):
        raise ManifestError("its actions are not a list in [ ]", guess=False)
    for number, step in enumerate(actions, 1):
        problem = _step_problem(step)
        if problem:
            raise ManifestError(f"step {number} {problem}", guess=False)
    return data
