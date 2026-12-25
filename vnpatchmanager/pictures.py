"""Downloading and opening pictures: covers, heroes and the other art, from servers, the cache or the user.

A server may answer with a login page, with far more data than a picture has,
or a byte at a time. A small file may hold a picture that takes gigabytes of
memory. So a download has a size limit and a deadline, and the dimensions are
looked at before anything is decoded.
"""

from __future__ import annotations

import io
import logging
import struct
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, NamedTuple, Optional, Tuple
from urllib.parse import urlsplit

import requests
import urllib3
from PIL import Image
from requests.adapters import HTTPAdapter

from .safe_write import atomic_write_bytes

__all__ = [
    "Download",
    "NotAPicture",
    "PictureTooLarge",
    "UnreachableHosts",
    "ask",
    "copy_picture",
    "download",
    "http_session",
    "open_picture",
    "picture_size",
]

logger = logging.getLogger(__name__)

USER_AGENT = "VNPM/2.0 (Linux; SteamDeck; github.com/user/VNPM)"

# The largest animated SteamGridDB pictures are well below this.
MAX_DOWNLOAD_BYTES = 25 * 1024 * 1024
# For a whole answer. The timeout of a request only limits the wait for the next bytes.
MAX_DOWNLOAD_SECONDS = 60.0
# A 4K hero has 5 million pixels and a photo of a phone up to 50 million.
MAX_PIXELS = 50_000_000

# What Steam, SteamGridDB and VNDB serve and what the file picker offers.
FORMATS = ("PNG", "JPEG", "WEBP", "GIF", "BMP", "ICO")

_READ_SIZE = 16 * 1024
_PNG_START = b"\x89PNG\r\n\x1a\n"


# ------------------------------------------------------------ opening


class NotAPicture(ValueError):
    """The data is no picture VNPM can use."""


class PictureTooLarge(NotAPicture):
    """The picture would take too much memory."""


def _check_size(width: int, height: int) -> None:
    if width * height > MAX_PIXELS:
        raise PictureTooLarge(f"The picture is too large ({width}x{height} pixels).")


def open_picture(data: bytes) -> Image.Image:
    """Open a picture of a reasonable size. Raises ``NotAPicture`` for anything else.

    Only the header is read here, so a damaged picture may still fail when it is decoded.
    """
    if data.startswith(b"\0\0\1\0"):
        # The size in an icon's header says nothing about a PNG inside it, and Pillow decodes that at once.
        start = data.find(_PNG_START)
        while start >= 0 and len(data) >= start + 24:
            _check_size(*struct.unpack(">II", data[start + 16:start + 24]))
            start = data.find(_PNG_START, start + 1)
    try:
        picture = Image.open(io.BytesIO(data), formats=FORMATS)
    except MemoryError:
        raise
    except Exception as exc:  # Pillow raises many kinds for damaged data
        raise NotAPicture(f"not a usable picture: {exc}") from exc
    try:
        _check_size(*picture.size)
    except NotAPicture:
        picture.close()
        raise
    return picture


def picture_size(data: bytes) -> Optional[Tuple[int, int]]:
    """Width and height when ``data`` is a picture that can be decoded to its end, else None."""
    try:
        with open_picture(data) as picture:
            width, height = picture.size
            # A JPEG is read to its end all the same, but takes less time and memory.
            picture.draft("RGB", (width // 8, height // 8))
            picture.load()
            return width, height
    except MemoryError:
        raise
    except Exception as exc:  # Pillow raises many kinds for damaged data
        logger.debug("Not a usable picture: %s", exc)
        return None


def copy_picture(source: Path, target: Path, accept: Callable[[int, int], bool] = lambda width, height: True) -> bool:
    """Copy ``source`` over ``target`` when it is a picture whose size ``accept`` takes."""
    try:
        data = source.read_bytes()
        size = picture_size(data) if data else None
        if size is None or not accept(*size):
            return False
        atomic_write_bytes(target, data)
        return True
    except FileNotFoundError:
        return False
    except OSError as exc:
        logger.warning("Could not copy the picture %s: %s", source, exc)
        return False


# ------------------------------------------------------------ downloading


class AnswerTooLarge(requests.exceptions.RequestException):
    """The server sent more than ``MAX_DOWNLOAD_BYTES``."""


class _LimitedAdapter(HTTPAdapter):
    """Reads each answer to its end, within the size limit and the deadline, and closes it otherwise."""

    def send(self, request, stream=False, timeout=None, verify=True, cert=None, proxies=None):  # type: ignore[no-untyped-def]
        deadline = time.monotonic() + MAX_DOWNLOAD_SECONDS
        response = super().send(request, stream=True, timeout=timeout, verify=verify, cert=cert, proxies=proxies)
        try:
            content = self._read(response, deadline)
        except BaseException:
            response.close()
            raise
        response._content = content  # what ``response.content`` returns
        response._content_consumed = True  # type: ignore[attr-defined]
        response.raw.release_conn()
        return response

    @staticmethod
    def _read(response: requests.Response, deadline: float) -> bytes:
        announced = response.headers.get("Content-Length", "")
        if announced.isdigit() and int(announced) > MAX_DOWNLOAD_BYTES:
            raise AnswerTooLarge(f"{announced} bytes announced", response=response)
        raw: Any = response.raw
        # ``read1`` returns what has come in. ``read`` waits until it has all it was asked for,
        # and an old urllib3 has nothing else, so it is asked for little.
        read: Callable[[], bytes] = (
            (lambda: raw.read1(_READ_SIZE, decode_content=True))
            if hasattr(raw, "read1") else (lambda: raw.read(512, decode_content=True))
        )
        parts, length = [], 0
        try:
            while part := read():
                parts.append(part)
                length += len(part)
                if length > MAX_DOWNLOAD_BYTES:
                    raise AnswerTooLarge(f"more than {MAX_DOWNLOAD_BYTES} bytes", response=response)
                if time.monotonic() > deadline:
                    raise requests.exceptions.ReadTimeout(
                        f"not complete after {MAX_DOWNLOAD_SECONDS:.0f} seconds", response=response
                    )
        except urllib3.exceptions.ReadTimeoutError as exc:
            raise requests.exceptions.ReadTimeout(exc, response=response) from exc
        except urllib3.exceptions.DecodeError as exc:
            raise requests.exceptions.ContentDecodingError(exc, response=response) from exc
        except urllib3.exceptions.HTTPError as exc:
            raise requests.exceptions.ConnectionError(exc, response=response) from exc
        return b"".join(parts)


def http_session() -> requests.Session:
    """A session whose answers are complete, limited in size and time, and closed."""
    session = requests.Session()
    session.mount("https://", _LimitedAdapter())
    session.mount("http://", _LimitedAdapter())
    return session


class Download(NamedTuple):
    data: Optional[bytes]
    #: False when the server may have the picture all the same: no connection, a timeout, too many requests, an error.
    certain: bool


class UnreachableHosts:
    """Servers that did not answer a moment ago, so that a scan without a network does not wait for each game."""

    FAILURES = 2  # in a row; a single lost connection is no sign of being offline
    RETRY_SECONDS = 120.0

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._failures: Dict[str, int] = {}
        self._down_since: Dict[str, float] = {}

    @staticmethod
    def _host(url: str) -> str:
        return urlsplit(url).netloc

    def skip(self, url: str) -> bool:
        with self._lock:
            since = self._down_since.get(self._host(url))
            return since is not None and time.monotonic() - since < self.RETRY_SECONDS

    def failed(self, url: str, at_once: bool = False) -> None:
        with self._lock:
            host = self._host(url)
            self._failures[host] = self._failures.get(host, 0) + 1
            if at_once or self._failures[host] >= self.FAILURES:
                self._down_since[host] = time.monotonic()

    def answered(self, url: str) -> None:
        with self._lock:
            self._failures.pop(self._host(url), None)
            self._down_since.pop(self._host(url), None)

    def clear(self) -> None:
        with self._lock:
            self._failures.clear()
            self._down_since.clear()


def ask(get: Callable[..., Any], url: str, timeout: float, hosts: Optional[UnreachableHosts] = None) -> Tuple[Any, bool]:
    """The good answer to a request, or None and whether the server said plainly that there is none.

    ``get`` is the method of a session, see ``http_session``. With ``hosts``, servers that are down are not asked.
    """
    if hosts is not None and hosts.skip(url):
        return None, False
    try:
        response = get(url, headers={"User-Agent": USER_AGENT}, timeout=timeout)
    except AnswerTooLarge as exc:
        logger.warning("Refused the download of %s: %s", url, exc)
        return None, True
    except Exception as exc:
        logger.warning("Failed to download %s: %s", url, exc)
        if hosts is not None and isinstance(exc, (requests.exceptions.ConnectionError, requests.exceptions.Timeout)):
            hosts.failed(url)
        return None, False
    status = response.status_code
    if hosts is not None:
        if status == 429:
            hosts.failed(url, at_once=True)
        else:
            hosts.answered(url)
    return (response, True) if status == 200 else (None, status in (404, 410))


def download(get: Callable[..., Any], url: str, timeout: float, hosts: Optional[UnreachableHosts] = None) -> Download:
    """The bytes at ``url``, see ``ask``."""
    response, certain = ask(get, url, timeout, hosts)
    if response is None:
        return Download(None, certain)
    return Download(response.content, True) if response.content else Download(None, False)
