#!/usr/bin/env python3
"""Make the list of visual novels on Steam that every Furokuya downloads, from VNDB's API.

Usage: make_vndb_list.py FILE

.github/workflows/vndb-list.yml runs this once a day and puts the file on the branch ``vndb-list``.
So VNDB is asked by one computer, however many people use Furokuya. It writes nothing when VNDB
did not answer everything, or sent far less than the list that comes with Furokuya has.
"""

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Any, Callable, Iterator, List, Optional

import requests

ROOT = Path(__file__).resolve().parent.parent
# Ensure parent directory is in path to import furokuya
sys.path.append(str(ROOT))

PAGE = 100  # the most VNDB sends in one answer
# VNDB allows 200 requests in 5 minutes and 1 second of its computing time in each minute.
PAUSE = 3.0
TRIES = 6
SMALLEST_PART = 0.95  # of the list that comes with Furokuya; less is a damaged answer
LICENSE = (
    "Data from VNDB (https://vndb.org), made available under the Open Database License 1.0: "
    "https://opendatacommons.org/licenses/odbl/1.0/. Any rights in individual contents are under the Database "
    "Contents License 1.0: https://opendatacommons.org/licenses/dbcl/1.0/"
)
STEAM = ["extlink", "=", "steam"]
# In all languages: VNDB's filter for English leaves out machine translations. with_patches keeps the English ones.
PATCHES = ["and", ["patch", "=", 1], ["or", ["minage", "=", 18], ["uncensored", "=", 1]]]


def ask(payload: dict[str, Any]) -> dict[str, Any]:
    """One answer of VNDB. Waits longer each time it is refused, and raises ValueError in the end."""
    from furokuya.pictures import USER_AGENT
    from furokuya.vndb_scanner import VNDBScanner

    problem = ""
    for attempt in range(TRIES):
        time.sleep(PAUSE if not attempt else 15 * 2 ** (attempt - 1))
        try:
            response = requests.post(VNDBScanner.API_URL, json=payload, headers={"User-Agent": USER_AGENT}, timeout=30)
            if response.status_code == 200:
                return response.json()
            problem = f"{response.status_code} {response.text[:200]}"
            if response.status_code != 429 and response.status_code < 500:
                break
        except (requests.exceptions.RequestException, ValueError) as exc:
            problem = str(exc)
    raise ValueError(f"VNDB did not answer: {problem}")


def releases(wanted: list[Any], fields: str, get: Callable[[dict[str, Any]], dict[str, Any]]) -> Iterator[dict[str, Any]]:
    """Every release that fits, by id: VNDB asks not to use page numbers for long lists."""
    after = None
    while True:
        filters = ["and", wanted, ["id", ">", after]] if after else wanted
        answer = get({"filters": filters, "fields": fields, "sort": "id", "results": PAGE})
        yield from answer["results"]
        if not answer["more"]:
            return
        after = answer["results"][-1]["id"]


def make_rows(get: Callable[[dict[str, Any]], dict[str, Any]]) -> list[dict[str, Any]]:
    from furokuya.vndb_scanner import PATCH_FIELDS, STEAM_FIELDS, VNDBScanner

    rows = VNDBScanner.release_rows(list(releases(STEAM, STEAM_FIELDS, get)))
    return VNDBScanner.with_patches(rows, list(releases(PATCHES, PATCH_FIELDS, get)))


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("file", type=Path)
    file = parser.parse_args(argv).file
    try:
        rows = make_rows(ask)
        games = {row["steam_appid"] for row in rows}
        expected = len(json.loads((ROOT / "vndb_steam_database.json").read_text(encoding="utf-8")))
        if len(games) < expected * SMALLEST_PART:
            raise ValueError(f"VNDB sent {len(games)} games, far fewer than the {expected} that come with Furokuya")
    except (ValueError, KeyError, TypeError) as exc:
        print(f"Error: {exc!r}. Nothing was written.", file=sys.stderr)
        return 1
    answer = {"license": LICENSE, "made_at": int(time.time()), "rows": rows}
    file.write_text(json.dumps(answer, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    print(f"{len(games)} games in {len(rows)} rows")
    return 0


if __name__ == "__main__":
    sys.exit(main())
