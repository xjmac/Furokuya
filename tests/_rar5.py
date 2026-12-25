"""Builds small stored (uncompressed) RAR5 files, since no program here can write RAR."""

import zlib
from pathlib import Path
from typing import NamedTuple, Optional

UNIX_LINK = 1
HARD_LINK = 4


class Member(NamedTuple):
    name: str
    data: bytes = b""
    link_kind: Optional[int] = None  # UNIX_LINK or HARD_LINK
    link_target: str = ""


def _number(value: int) -> bytes:
    """RAR5's variable length number: 7 bits per byte, low bits first."""
    out = bytearray()
    while value > 0x7F:
        out.append(value & 0x7F | 0x80)
        value >>= 7
    out.append(value)
    return bytes(out)


def _block(body: bytes) -> bytes:
    sized = _number(len(body)) + body
    return zlib.crc32(sized).to_bytes(4, "little") + sized


def _file_block(member: Member) -> bytes:
    extra = b""
    if member.link_kind is not None:
        target = member.link_target.encode()
        record = _number(5) + _number(member.link_kind) + _number(0) + _number(len(target)) + target
        extra = _number(len(record)) + record
    name = member.name.encode()
    mode = 0o120777 if member.link_kind == UNIX_LINK else 0o100644
    body = (
        _number(2)  # file header
        + _number(3 if extra else 2)  # has data, and an extra area
        + (_number(len(extra)) if extra else b"")
        + _number(len(member.data))  # packed size
        + _number(4)  # has a CRC
        + _number(len(member.data))  # unpacked size
        + _number(mode)
        + zlib.crc32(member.data).to_bytes(4, "little")
        + _number(0)  # stored
        + _number(1)  # made on Unix
        + _number(len(name))
        + name
        + extra
    )
    return _block(body) + member.data


def write_rar5(path: Path, *members: Member) -> Path:
    main = _block(_number(1) + _number(0) + _number(0))
    end = _block(_number(5) + _number(0) + _number(0))
    path.write_bytes(b"Rar!\x1a\x07\x01\x00" + main + b"".join(map(_file_block, members)) + end)
    return path
