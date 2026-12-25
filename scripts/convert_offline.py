"""Turn a Steam console licence dump into a list of game names, using the local Steam cache.

Usage: convert_offline.py [--input FILE] [--output FILE]

The dump and the result hold personal library data, so the result is written
next to the input file (not into the current directory) and only the owner can
read it. Nothing from either file is printed.
"""

import argparse
import os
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

    from vnpatchmanager.license_export import export_license_names

    return export_license_names(input_path, output_path)


if __name__ == "__main__":
    sys.exit(main())
