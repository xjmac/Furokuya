"""Dynamic version resolver for Furokuya.

Computes semantic versions automatically from Git tags and commit offsets:
- Tag 'v0.1.0' with 0 commits -> '0.1.0'
- Tag 'v0.1.0' with 3 commits -> '0.1.3'
- Tag 'v1.0.0' with 2 commits -> '1.0.2'
An installed copy has no repository: install.sh runs this file to record the version
and the commit of what it installs in BUILD_INFO_NAME. A download from GitHub has no
history to count commits in, so its version is DEFAULT_VERSION with the commit behind it
('0.2.0+g1234567'), or that of the release an update from the window has downloaded. Changed files in the checkout add '+modified'.
Without either it falls back to importlib.metadata or DEFAULT_VERSION.
"""

import functools
import json
from pathlib import Path
import re
import subprocess
import sys
from typing import Dict, List, Optional

DEFAULT_VERSION = "0.6.1"
APP_NAME = "Furokuya"
BUILD_INFO_NAME = "build_info.json"


def _read_build_info(path: Path) -> Dict[str, str]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {key: value for key, value in data.items() if isinstance(value, str)} if isinstance(data, dict) else {}


def _git(root: Path, *args: str) -> Optional[str]:
    try:
        done = subprocess.run(
            ["git", *args], cwd=str(root), capture_output=True, text=True, timeout=10, check=False
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return done.stdout.strip() if done.returncode == 0 else None


def build_info(source: Path, downloaded_commit: str = "", release: str = "") -> Dict[str, str]:
    """What can be said about the source in ``source``: ``version``, and ``commit`` when it is known.

    ``release`` is the version of the release that was downloaded, if it was one.
    """
    if downloaded_commit and release:
        return {"version": release, "commit": downloaded_commit}
    if downloaded_commit:
        return {"version": f"{DEFAULT_VERSION}+g{downloaded_commit[:7]}", "commit": downloaded_commit}
    commit = _git(source, "rev-parse", "HEAD") if (source / ".git").exists() else None
    if not commit:
        return {"version": DEFAULT_VERSION}
    version = _resolve_version(source)
    if _git(source, "status", "--porcelain", "--untracked-files=no"):
        version += "+modified"
    return {"version": version, "commit": commit}


def _resolve_version(repo_root: Optional[Path] = None) -> str:
    if repo_root is None:
        repo_root = Path(__file__).resolve().parent.parent

    # 1. Try resolving via git describe
    try:
        git_dir = repo_root / ".git"
        if git_dir.exists():
            # Describe against release tags matching vX.Y.Z
            res = subprocess.run(
                ["git", "describe", "--tags", "--match", "v[0-9]*", "--long"],
                cwd=str(repo_root),
                capture_output=True,
                text=True,
                timeout=2,
                check=False
            )
            if res.returncode == 0 and res.stdout.strip():
                # Format: v0.2.0-3-g7628ea9
                out = res.stdout.strip()
                match = re.match(r"^v?(\d+)\.(\d+)\.(\d+)-(\d+)-g[0-9a-f]+$", out)
                if match:
                    major, minor, base_patch, commits = match.groups()
                    effective_patch = int(base_patch) + int(commits)
                    return f"{major}.{minor}.{effective_patch}"

            # If no semantic tags exist yet, compute relative to repository root
            res_count = subprocess.run(
                ["git", "rev-list", "--count", "HEAD"],
                cwd=str(repo_root),
                capture_output=True,
                text=True,
                timeout=2,
                check=False
            )
            if res_count.returncode == 0 and res_count.stdout.strip().isdigit():
                count = int(res_count.stdout.strip())
                # Base is 0.2.0
                patch_num = max(0, count - 1)
                return f"0.2.{patch_num}"
    except Exception:
        pass

    # 2. What install.sh recorded for this copy
    recorded = _read_build_info(repo_root / "furokuya" / BUILD_INFO_NAME).get("version")
    if recorded:
        return recorded

    # 3. Try resolving via package metadata (installed wheel / egg)
    try:
        from importlib.metadata import version
        pkg_version = version("furokuya")
        if pkg_version:
            return pkg_version
    except Exception:
        pass

    # 4. Static fallback default
    return DEFAULT_VERSION


@functools.lru_cache(maxsize=1)
def _get_default_version() -> str:
    return _resolve_version(None)


def get_version(repo_root: Optional[Path] = None) -> str:
    """Returns the dynamic semantic version string computed from git repository metadata."""
    if repo_root is None:
        return _get_default_version()
    return _resolve_version(repo_root)


setattr(get_version, "cache_clear", _get_default_version.cache_clear)


def __getattr__(name: str):
    if name in ("APP_VERSION", "__version__"):
        val = get_version()
        globals()[name] = val
        return val
    raise AttributeError(f"module '{__name__}' has no attribute '{name}'")


# Type hints for lazy module attributes (PEP 562)
APP_VERSION: str
__version__: str

__all__ = ["APP_NAME", "APP_VERSION", "__version__", "DEFAULT_VERSION", "get_version"]


def _record(args: List[str]) -> int:
    """``version.py SOURCE OUTPUT [COMMIT [RELEASE]]``, run by install.sh."""
    if len(args) not in (2, 3, 4):
        print("Usage: version.py SOURCE OUTPUT [COMMIT [RELEASE]]", file=sys.stderr)
        return 2
    info = build_info(Path(args[0]), *args[2:])
    Path(args[1]).write_text(json.dumps(info) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(_record(sys.argv[1:]))
