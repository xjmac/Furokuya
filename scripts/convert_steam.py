"""Turn a Steam console licence dump into a list of game names, using Steam's public app list.

Usage: convert_steam.py [--input FILE] [--output FILE]

The result holds personal library data, so it is written next to the input
file and only the owner can read it.
"""

import argparse
import os
import re
import sys
from pathlib import Path
from typing import List, Optional

import requests

APP_LIST_URL = "https://api.steampowered.com/ISteamApps/GetAppList/v2/"


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--input", "-i", default="raw_licenses.txt", help="console dump to read")
    parser.add_argument("--output", "-o", help="where to write the names (default: my_steam_games.txt next to the input)")
    args = parser.parse_args(argv)

    input_path = Path(args.input)
    output_path = Path(args.output) if args.output else input_path.resolve().parent / "my_steam_games.txt"
    if not input_path.exists():
        print(f"Error: '{input_path}' not found. Please create it first.")
        return 1

    print("Fetching latest Steam AppID index... (This may take a moment)")
    try:
        response = requests.get(APP_LIST_URL, headers={"User-Agent": "Mozilla/5.0 (X11; Linux x86_64)"}, timeout=15)
        response.raise_for_status()
        steam_data = response.json()
        # Map AppID -> Game Name
        app_mapping = {str(app["appid"]): app["name"] for app in steam_data["applist"]["apps"]}
    except Exception as e:
        print(f"Error fetching Steam API data: {e}")
        return 1

    text = input_path.read_text(encoding="utf-8", errors="ignore")
    # Patterns like "AppID 12345" or ": 12345"; fall back to any 3-7 digit number.
    found_ids = set(re.findall(r"(?:AppID\s*|:\s*)(\d+)", text))
    if not found_ids:
        found_ids = set(re.findall(r"\b\d{3,7}\b", text))

    games_list = sorted(app_mapping[i] for i in found_ids if i in app_mapping and app_mapping[i].strip())

    fd = os.open(output_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        for game in games_list:
            f.write(f"{game}\n")
    os.chmod(output_path, 0o600)

    print(f"\nSuccess! Found {len(games_list)} unique games.")
    print(f"Your clean list has been exported to: {output_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
