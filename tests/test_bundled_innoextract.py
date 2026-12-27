"""The innoextract that ships with Furokuya is still the one that was compared with the official release."""

import hashlib
import re
from pathlib import Path

FOLDER = Path(__file__).resolve().parents[1] / "tools" / "innoextract"
SHA256 = "7a8ad941deeb0de8d1f804830f339fd17e27cfbce473615d79d1d65c106884e9"


def test_the_bundled_program_is_the_recorded_one():
    assert hashlib.sha256((FOLDER / "innoextract").read_bytes()).hexdigest() == SHA256
    origin = (FOLDER / "ORIGIN.md").read_text(encoding="utf-8")
    assert re.findall(r"SHA-256 ([0-9a-f]{64})", origin) == [SHA256]
    version = (FOLDER / "version").read_text(encoding="utf-8").strip()
    assert f"calls itself innoextract {version} " in origin
