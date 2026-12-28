"""Updating an installed Furokuya to the newest release, from its own window.

Only releases on GitHub count, never the newest commit. The installer of that release does the
work. While the window is open it downloads everything and makes the new version complete beside the
installed one. Then it writes ``@ready`` and waits: ``go`` on its input means that the window
closes, and only after that the new version is put in place. Without ``go`` nothing is changed.
Meanwhile ``update_window.py`` stands in for the window, in the same process, so Steam goes on
showing Furokuya as running. It starts the launcher again at the end.

An older Furokuya runs the installer of a newer release, so what they say to each other must stay:
the variables in ``Installation._env``, and the lines ``@step TEXT``, ``@ready`` and ``go``.
"""

import json
import logging
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

import requests

from .exceptions import FurokuyaError
from .version import BUILD_INFO_NAME, get_version

logger = logging.getLogger(__name__)

API = "https://api.github.com/repos/xjmac/Furokuya"
RAW = "https://raw.githubusercontent.com/xjmac/Furokuya"
RELEASES_PAGE = "https://github.com/xjmac/Furokuya/releases"
RESULT_NAME = "update-result.json"
LOG_NAME = "update.log"
_TIMEOUT = 20
_POLL_S = 0.2
_NOTES_LENGTH = 2500
# Puts a picture into this file, and answers with the left, the top and the width of the bar on it
Paint = Callable[[Path], Tuple[int, int, int]]


class UpdateError(FurokuyaError):
    """Looking for an update, or preparing one, did not work. Nothing was changed."""


class UpdateCancelled(UpdateError):
    """The user stopped it."""


@dataclass(frozen=True)
class Release:
    tag: str  # v0.3.0
    commit: str
    notes: str
    url: str

    @property
    def version(self) -> str:
        return self.tag[1:]


@dataclass(frozen=True)
class Result:
    """How the last update ended, for the first window after it."""

    version: str
    worked: bool
    problems: str


def install_dir() -> Path:
    """Where install.sh puts Furokuya."""
    return Path.home() / ".local" / "share" / "furokuya"


def can_update() -> bool:
    """False for a copy that install.sh did not make, such as a checkout run with start.sh."""
    here = Path(__file__).resolve().parent.parent
    return here == install_dir().resolve() and (here / "bin" / "furokuya").is_file() and not (here / ".git").exists()


# -- looking for one


def _get(url: str) -> Any:
    headers = {"Accept": "application/vnd.github+json", "User-Agent": f"Furokuya/{get_version()}"}
    try:
        response = requests.get(url, headers=headers, timeout=_TIMEOUT)
    except requests.RequestException as exc:
        logger.warning("GitHub could not be reached: %s", exc)
        raise UpdateError("GitHub could not be reached. Is there an internet connection?") from exc
    if response.status_code in (403, 429):
        raise UpdateError("GitHub got too many requests from this network. Try again in an hour.")
    return response


def _json(url: str) -> Dict[str, Any]:
    return _object(_get(url))


def _object(response: Any) -> Dict[str, Any]:
    try:
        response.raise_for_status()
        data = response.json()
    except (requests.RequestException, ValueError) as exc:
        logger.warning("GitHub's answer cannot be used: %s", exc)
        raise UpdateError("GitHub gave an answer Furokuya cannot use. Try again later.") from exc
    if not isinstance(data, dict):
        raise UpdateError("GitHub gave an answer Furokuya cannot use. Try again later.")
    return data


def newer_release() -> Optional[Release]:
    """The newest release when it is newer than this Furokuya. GitHub leaves out drafts and pre-releases."""
    response = _get(f"{API}/releases/latest")
    if response.status_code == 404:
        return None  # there is no release yet
    data = _object(response)
    tag = str(data.get("tag_name") or "")
    if not re.fullmatch(r"v\d+\.\d+\.\d+", tag):
        raise UpdateError(f"The newest release has a name Furokuya does not know: {tag or 'none'}.")
    if get_version() == tag[1:]:
        return None
    commit = str(_json(f"{API}/commits/{tag}").get("sha") or "")
    if not re.fullmatch(r"[0-9a-f]{40}", commit):
        raise UpdateError("GitHub gave an answer Furokuya cannot use. Try again later.")
    if not _is_newer(tag[1:], commit):
        return None
    return Release(tag, commit, plain_notes(str(data.get("body") or "")), f"{RELEASES_PAGE}/tag/{tag}")


def _is_newer(version: str, commit: str) -> bool:
    """GitHub knows which of two commits came first. A copy of the main branch can be ahead of the newest release."""
    mine = _installed_commit()
    if mine:
        try:
            # The second page has the answer without the list of changed files.
            order = _json(f"{API}/compare/{mine}...{commit}?per_page=1&page=2").get("status")
        except UpdateError:
            order = None  # a commit that was never on GitHub
        if order in ("ahead", "behind", "identical"):
            return order == "ahead"
    return _numbers(version) > _numbers(get_version())


def _installed_commit() -> str:
    try:
        data = json.loads((Path(__file__).parent / BUILD_INFO_NAME).read_text(encoding="utf-8"))
        commit = data.get("commit")
    except (OSError, ValueError, AttributeError):
        return ""
    return commit if isinstance(commit, str) and re.fullmatch(r"[0-9a-f]{40}", commit) else ""


def _numbers(version: str) -> Tuple[int, ...]:
    return tuple(int(number) for number in re.split(r"[^\d.]", version, maxsplit=1)[0].split(".") if number)


def plain_notes(text: str) -> str:
    """Release notes without the signs of Markdown, and not longer than one wants to read here."""
    text = re.sub(r"<!--.*?-->", "", text.replace("\r\n", "\n"), flags=re.DOTALL)
    text = re.sub(r"!?\[([^\]]*)\]\([^)]*\)", r"\1", text)
    text = re.sub(r"^#+ *", "", text, flags=re.MULTILINE)
    text = re.sub(r"^( *)[-*] +", r"\1• ", text, flags=re.MULTILINE)
    text = re.sub(r"\n{3,}", "\n\n", text.replace("**", "").replace("`", "")).strip()
    if len(text) > _NOTES_LENGTH:
        text = text[:_NOTES_LENGTH].rsplit("\n", 1)[0].rstrip() + "\n…"
    return text


# -- doing it


class Installation:
    """The installer of ``release`` at work. One thread runs ``prepare``; ``cancel`` may come from another."""

    def __init__(self, release: Release):
        self.release = release
        self.log = install_dir() / LOG_NAME
        self._folder = Path()  # for the installer, once it is fetched
        self._process: Optional["subprocess.Popen[bytes]"] = None
        self._cancelled = threading.Event()

    def prepare(self, on_step: Callable[[str], None]) -> None:
        """Returns when the new version is complete. Raises UpdateError, and then nothing was changed."""
        try:
            self._start(self._fetch_installer())
            self._follow(on_step)
        except BaseException:
            self.stop()
            raise

    def _fetch_installer(self) -> Path:
        response = _get(f"{RAW}/{self.release.commit}/install.sh")
        script = response.content
        if response.status_code != 200 or not script.startswith(b"#!") or b"FUROKUYA_UPDATE_WINDOW" not in script:
            raise UpdateError("The installer of this version could not be downloaded.")
        self._folder = Path(tempfile.mkdtemp(prefix="furokuya-update-"))
        path = self._folder / "install.sh"
        path.write_bytes(script)
        return path

    def _env(self) -> Dict[str, str]:
        env = plain_environment()
        # Steam's own libraries are for games. The programs of the system may not start with them.
        env.pop("LD_PRELOAD", None)
        system_libraries = env.pop("SYSTEM_LD_LIBRARY_PATH", None)
        if system_libraries is not None:
            env.pop("LD_LIBRARY_PATH", None)
            if system_libraries:
                env["LD_LIBRARY_PATH"] = system_libraries
        env["FUROKUYA_RELEASE"] = self.release.tag
        env["FUROKUYA_COMMIT"] = self.release.commit
        env["FUROKUYA_UPDATE_WINDOW"] = str(os.getpid())
        return env

    def _start(self, script: Path) -> None:
        if self._cancelled.is_set():
            raise UpdateCancelled("The update was cancelled.")
        try:
            # A file and not a pipe: the installer goes on writing when this program is gone.
            with open(self.log, "wb") as log:
                self._process = subprocess.Popen(
                    ["bash", str(script)], stdin=subprocess.PIPE, stdout=log, stderr=subprocess.STDOUT,
                    cwd=str(self._folder), env=self._env(), start_new_session=True,
                )
        except OSError as exc:
            raise UpdateError(f"The installer could not be started: {exc}") from exc

    def _follow(self, on_step: Callable[[str], None]) -> None:
        assert self._process is not None
        with open(self.log, encoding="utf-8", errors="replace") as log:
            rest = ""
            while True:
                ended = self._process.poll() is not None  # before reading, so that nothing is missed
                *lines, rest = (rest + log.read()).split("\n")
                for line in lines:
                    if line == "@ready":
                        return
                    if line.startswith("@step "):
                        on_step(line[len("@step "):])
                if self._cancelled.is_set():
                    raise UpdateCancelled("The update was cancelled.")
                if ended:
                    raise UpdateError(problems_in(self.log) or f"The installer stopped. See {self.log}")
                self._cancelled.wait(_POLL_S)

    def cancel(self) -> None:
        self._cancelled.set()

    @property
    def cancelled(self) -> bool:
        return self._cancelled.is_set()

    def stop(self) -> None:
        """End the installer before ``go``. It cleans up after itself."""
        process = self._process
        if process is not None:
            if process.stdin is not None:
                process.stdin.close()
            if process.poll() is None:
                try:
                    os.killpg(process.pid, signal.SIGTERM)
                    process.wait(10)
                except (OSError, subprocess.TimeoutExpired):
                    logger.warning("The installer of the update has not ended yet")
        if self._folder != Path():
            shutil.rmtree(self._folder, ignore_errors=True)

    def hand_over(self, geometry: str, start_again: bool, paint: Optional[Paint] = None) -> Callable[[], None]:
        """Tell the installer to go on. After an error, ``stop`` it. The result is for the end of this program, when its window is gone.

        ``paint`` puts a picture for the window meanwhile into a file, and says where the bar is on it.
        """
        process = self._process
        assert process is not None and process.stdin is not None
        # A copy: the installer is about to replace this one.
        script = self._folder / "update_window.py"
        shutil.copyfile(Path(__file__).with_name("update_window.py"), script)
        order: Dict[str, Any] = {
            "pid": process.pid, "version": self.release.version, "geometry": geometry, "folder": str(self._folder),
            "result": str(install_dir() / RESULT_NAME),
            "start": [str(install_dir() / "bin" / "furokuya"), *sys.argv[1:]] if start_again else [],
        }
        if start_again and paint is not None:
            picture = self._folder / "update.png"
            try:
                order["bar"] = paint(picture)
                order["picture"] = str(picture)
            except Exception as exc:  # the window can do without
                logger.warning("No picture for the window of the update: %s", exc)
        # The Python behind the environment, which the installer may replace as well.
        command = [os.path.realpath(sys.executable), "-I", str(script), json.dumps(order)]
        try:
            process.stdin.write(b"go\n")
            process.stdin.close()
        except OSError as exc:
            raise UpdateError(problems_in(self.log) or f"The installer stopped. See {self.log}") from exc

        def replace_this_program() -> None:
            os.execve(command[0], command, plain_environment())

        return replace_this_program


def plain_environment() -> Dict[str, str]:
    """The environment without what the launcher added, since it is going to add it again."""
    env = dict(os.environ)
    here = str(install_dir().resolve())
    paths = [path for path in env.pop("PYTHONPATH", "").split(os.pathsep) if path and os.path.realpath(path) != here]
    if paths:
        env["PYTHONPATH"] = os.pathsep.join(paths)
    return env


# -- how it ended


def problems_in(log: Path) -> str:
    """What the installer says went wrong."""
    try:
        lines = log.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return ""
    return "\n".join(_said(lines, "❌") or _said(lines, "  • "))


def _said(lines: Sequence[str], sign: str) -> List[str]:
    """The lines with this sign, without it and without what the window says itself."""
    found = [line[len(sign):].strip() for line in lines if line.startswith(sign)]
    return [re.sub(r"^Error: | *Nothing was changed\.$", "", line) for line in found]


def take_result() -> Optional[Result]:
    """How the last update ended. Only the first call after it gets an answer."""
    path = install_dir() / RESULT_NAME
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        path.unlink()
        version, code = str(data["version"]), int(data["code"])
    except FileNotFoundError:
        return None
    except (OSError, ValueError, KeyError, TypeError) as exc:
        logger.warning("The result of the last update cannot be read: %s", exc)
        return None
    return Result(version, get_version() == version, problems_in(install_dir() / LOG_NAME) if code else "")
