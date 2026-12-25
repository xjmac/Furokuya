"""A LunaTranslator install with settings and history of the user, and runs of VNPM that are killed half-way."""

import contextlib
import hashlib
import io
import os
import pathlib
import signal
import traceback
import zipfile
from pathlib import Path
from unittest.mock import MagicMock, patch

from vnpatchmanager import luna

APP = "LunaTranslator_x64"
# Everything that changes names on a drive.
OPERATIONS = ("replace", "rename", "unlink", "remove", "rmdir", "mkdir")
OWN = {
    "userconfig/config.json": b'{"theme": "dark"}',
    "userconfig/games/one.json": b"game settings",
    "cache/history.db": b"translations",
    "cache/models/big.bin": b"model",
}
LEAVINGS = ("cache/temp/x", "cache/update/new.zip", "cache/update_old/y")


def app_dir(share: Path) -> Path:
    return luna.luna_install_dir(share) / APP


def write(folder: Path, files: dict) -> None:
    for name, data in files.items():
        path = folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)


def read(folder: Path) -> dict:
    return {str(path.relative_to(folder)): path.read_bytes() for path in sorted(folder.rglob("*")) if path.is_file()}


def make_install(share: Path) -> Path:
    app = app_dir(share)
    write(app, {"LunaTranslator.exe": b"MZ old", "files/plugin.dll": b"old plugin", **OWN})
    write(app, {name: b"rubbish" for name in LEAVINGS})
    luna.write_wrapper(share)
    return app


def own_files(share: Path) -> dict:
    app = app_dir(share)
    return {name: data for name, data in read(app).items() if name.split("/")[0] in ("userconfig", "cache")}


@contextlib.contextmanager
def release(files=None):
    """The newest release on GitHub: by default it ships settings of its own, as the real one can."""
    files = files or {"LunaTranslator.exe": b"MZ new", "files/new.dll": b"new", "userconfig/config.json": b"default",
                      "cache/readme.txt": b"default"}
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, data in files.items():
            archive.writestr(f"{APP}/{name}", data)
    data = buffer.getvalue()
    asset = {"name": luna.LUNA_ASSET_NAME, "size": len(data), "digest": f"sha256:{hashlib.sha256(data).hexdigest()}",
             "browser_download_url": "https://example.invalid/luna.zip"}
    metadata = MagicMock(**{"json.return_value": {"tag_name": "v2", "assets": [asset]}})
    download = MagicMock(**{"iter_content.side_effect": lambda chunk_size: iter([data])})
    with patch("vnpatchmanager.luna.requests.get", side_effect=lambda url, **_kw: metadata if "api." in url else download):
        yield


def install(share: Path) -> dict:
    with release():
        return luna.install_luna(share_dir=share)


def remove(share: Path) -> dict:
    return luna.remove_luna(share_dir=share)


def replace_os_call(name: str, call, *, set_attribute=setattr) -> None:
    """Make ``os.<name>`` run ``call``, for pathlib too: up to Python 3.10 pathlib keeps its own references."""
    set_attribute(os, name, call)
    accessor = getattr(pathlib, "_normal_accessor", None)
    if hasattr(accessor, name):
        set_attribute(accessor, name, call)


def killed_at(step: int, action, *, operations=OPERATIONS) -> bool:
    """Run ``action`` in a child that dies right before its file operation number ``step``. False when it got through."""
    pid = os.fork()
    if pid == 0:
        done = 0

        def counted(real):
            def call(*args, **kwargs):
                nonlocal done
                done += 1
                if done == step:
                    os.kill(os.getpid(), signal.SIGKILL)
                return real(*args, **kwargs)
            return call

        try:
            for name in operations:
                replace_os_call(name, counted(getattr(os, name)))
            action()
            os._exit(0)
        except BaseException:
            traceback.print_exc()
            os._exit(1)
    _pid, status = os.waitpid(pid, 0)
    if os.WIFSIGNALED(status):
        return True
    assert os.WEXITSTATUS(status) == 0, "the action itself failed"
    return False
