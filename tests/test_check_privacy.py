"""Tests for scripts/check_privacy.py content rules (A3-L12)."""
import importlib.util
from pathlib import Path

import pytest

_SPEC = importlib.util.spec_from_file_location(
    "check_privacy", Path(__file__).resolve().parents[1] / "scripts" / "check_privacy.py"
)
cp = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(cp)


# Built from pieces so this file itself holds no mount path or LAN address.
_MNT = "/" + "mnt"
_LAN = "192.168" + "."
_KEY = "a1b2c3d4e5f6" + "a7b8c9d0e1f2a3b4"
_PW = "hunter" + "22"


def _reasons(line):
    return [why for rx, why in cp.CONTENT_RES if rx.search(line)]


@pytest.mark.parametrize(
    "line, why",
    [
        ("steamgriddb_api" + '_key = "' + _KEY + '"', "API key or token literal"),
        ('"api_' + 'key": "' + _KEY + '"', "API key or token literal"),
        ("smb_pass" + 'word = "' + _PW + '"', "SMB/share password"),
        ('"smb_pass' + 'word": "' + _PW + '"', "SMB/share password"),
        ("sm" + "b://someone:" + _PW + "@host/share", "URL with embedded credentials"),
        (_MNT + "/media/vn/Sample", "real mount path"),
        (_MNT + "/disk2/games", "real mount path"),
        ("server " + _LAN + "7.31", "private IP address"),
        ("host 10." + "1.2.3 up", "private IP address"),
        ("host 172." + "20.0.9", "private IP address"),
    ],
)
def test_content_rules_flag_private_data(line, why):
    assert why in _reasons(line)


@pytest.mark.parametrize(
    "line",
    [
        'smb_password = ""',
        '"smb_password": ""',
        'api_key = "fake-key"',
        'self.config["smb_password"] = password',
        "/mnt/user/games",
        "placeholder " + _LAN + "1.100 and 10.0.0.50",
        "public 8.8.8.8 and 127.0.0.1 and 172.32.0.1",
        "version 10.0",
    ],
)
def test_content_rules_allow_placeholders(line):
    assert _reasons(line) == []
