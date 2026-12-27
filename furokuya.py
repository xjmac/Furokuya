#!/usr/bin/env python3
"""
Furokuya
Automated visual novel patch manager for Linux and Steam Deck.
"""

import sys
from pathlib import Path

# Ensure package directory is importable even if run directly
sys.path.insert(0, str(Path(__file__).resolve().parent))

from furokuya.cli import main

if __name__ == "__main__":
    main()

