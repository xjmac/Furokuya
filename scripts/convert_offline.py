"""Turn a Steam console licence dump into a list of game names, using the local Steam cache.

Usage: convert_offline.py [--input FILE] [--output FILE]

The dump and the result hold personal library data, so the result is written
next to the input file (not into the current directory) and only the owner can
read it. Nothing from either file is printed.
"""

import argparse
import os
import re
import sys
from pathlib import Path
from typing import List, Optional

# Ensure parent directory is in path to import vnpatchmanager
sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--input", "-i", default="raw_licenses.txt", help="console dump to read")
    parser.add_argument("--output", "-o", help="where to write the names (default: my_steam_games.txt next to the input)")
    args = parser.parse_args(argv)

    input_path = Path(args.input)
    output_path = Path(args.output) if args.output else input_path.resolve().parent / "my_steam_games.txt"
    if not input_path.exists():
        print(f"Error: {input_path} not found!")
        return 1

    raw_content = input_path.read_text(encoding="utf-8", errors="ignore")
    # Any string of numbers from 3 to 7 digits is a candidate AppID.
    found_ids = set(re.findall(r"\b\d{3,7}\b", raw_content))
    if not found_ids:
        print(f"Error: Could not extract any AppIDs from {input_path}.")
        return 1

    print(f"Extracted {len(found_ids)} AppIDs from the console dump. Translating offline...")

    from vnpatchmanager.steam_scanner import SteamScanner

    owned_games = SteamScanner.get_owned_games()
    names = sorted({owned_games[app_id]["name"] for app_id in found_ids if app_id in owned_games})
    if not names:
        print("Could not resolve any game names from the local Steam cache. Start Steam once so it fills the cache.")
        return 1

    fd = os.open(output_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as out_f:
        for name in names:
            out_f.write(f"{name}\n")
    os.chmod(output_path, 0o600)
    print(f"Success! Translated and exported {len(names)} games to {output_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
