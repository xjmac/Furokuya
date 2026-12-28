import json
import re
import subprocess
import sys
from unittest.mock import patch, MagicMock
from pathlib import Path
from furokuya import version
from furokuya.version import get_version, DEFAULT_VERSION


def test_get_version_in_live_repo():
    ver = get_version()
    assert isinstance(ver, str)
    assert ver.startswith("0.1.") or ver.startswith("0.") or ver.startswith("1.")
    # Worked out from this checkout, or the package version where there is none.
    assert re.fullmatch(r"\d+\.\d+\.\d+", ver)
    assert ver == get_version(repo_root=Path(__file__).resolve().parents[1])


def test_get_version_counts_the_commits_of_a_real_repository(tmp_path):
    def git(*args):
        subprocess.run(
            ["git", "-c", "user.name=Developer", "-c", "user.email=dev@example.invalid", "-c", "commit.gpgsign=false",
             "-c", "tag.gpgsign=false", "-c", "core.hooksPath=/dev/null", *args],
            cwd=tmp_path, check=True, capture_output=True,
        )

    git("init", "-q")
    git("commit", "-q", "--allow-empty", "-m", "first")
    git("commit", "-q", "--allow-empty", "-m", "second")
    assert get_version(repo_root=tmp_path) == "0.2.1"  # no release yet: commits after the first one
    git("tag", "v0.3.0")
    assert get_version(repo_root=tmp_path) == "0.3.0"
    git("commit", "-q", "--allow-empty", "-m", "third")
    assert get_version(repo_root=tmp_path) == "0.3.1"


def test_get_version_from_git_describe():
    # Tag v0.1.0 with 3 commits ahead -> 0.1.3
    mock_res = MagicMock()
    mock_res.returncode = 0
    mock_res.stdout = "v0.1.0-3-g7628ea9\n"

    with patch("subprocess.run", return_value=mock_res), \
         patch("pathlib.Path.exists", return_value=True):
        ver = get_version(repo_root=Path("/fake/repo"))
        assert ver == "0.1.3"


def test_get_version_major_version_bump():
    # Tag v1.0.0 with 2 commits ahead -> 1.0.2
    mock_res = MagicMock()
    mock_res.returncode = 0
    mock_res.stdout = "v1.0.0-2-gabc1234\n"

    with patch("subprocess.run", return_value=mock_res), \
         patch("pathlib.Path.exists", return_value=True):
        ver = get_version(repo_root=Path("/fake/repo"))
        assert ver == "1.0.2"


def test_get_version_exact_tag():
    # Exact tag v2.0.0 with 0 commits -> 2.0.0
    mock_res = MagicMock()
    mock_res.returncode = 0
    mock_res.stdout = "v2.0.0-0-gabc1234\n"

    with patch("subprocess.run", return_value=mock_res), \
         patch("pathlib.Path.exists", return_value=True):
        ver = get_version(repo_root=Path("/fake/repo"))
        assert ver == "2.0.0"


def test_get_version_commit_count_fallback():
    # Describe fails, but rev-list succeeds
    def mock_run(cmd, *args, **kwargs):
        res = MagicMock()
        if "describe" in cmd:
            res.returncode = 1
            res.stdout = ""
        else:
            res.returncode = 0
            res.stdout = "5\n"
        return res

    with patch("subprocess.run", side_effect=mock_run), \
         patch("pathlib.Path.exists", return_value=True):
        ver = get_version(repo_root=Path("/fake/repo"))
        assert ver == "0.2.4"


def test_get_version_non_git_package_fallback():
    with patch("subprocess.run", side_effect=Exception("Git not found")), \
         patch("importlib.metadata.version", return_value="0.1.0"):
        ver = get_version(repo_root=Path("/fake/non_git_repo"))
        assert ver == "0.1.0"


def test_get_version_total_fallback():
    with patch("subprocess.run", side_effect=Exception("Git not found")), \
         patch("importlib.metadata.version", side_effect=Exception("No package")):
        ver = get_version(repo_root=Path("/fake/non_git_repo"))
        assert ver == DEFAULT_VERSION


def test_version_module_getattr_and_caching():
    import pytest
    import furokuya.version as vmod

    # 1. Test get_version caching
    vmod.get_version.cache_clear()
    v1 = vmod.get_version()
    assert isinstance(v1, str)

    # Calling get_version again must return cached value without executing subprocess
    with patch("subprocess.run") as mock_run:
        assert vmod.get_version() == v1
        mock_run.assert_not_called()

    # 2. Test __getattr__ for APP_VERSION and __version__
    # Remove from globals if present to force __getattr__ invocation
    vmod.__dict__.pop("APP_VERSION", None)
    vmod.__dict__.pop("__version__", None)

    app_ver = vmod.APP_VERSION
    mod_ver = vmod.__version__
    assert app_ver == v1
    assert mod_ver == v1

    # 3. Invalid attribute raises AttributeError
    with pytest.raises(AttributeError):
        _ = vmod.NON_EXISTENT_ATTR




NO_GIT = """
import subprocess, sys

real = subprocess.Popen

class Popen(real):
    def __init__(self, args, *rest, **kwargs):
        if args[0] == "git":
            raise SystemExit(f"git ran at import: {args}")
        super().__init__(args, *rest, **kwargs)

subprocess.Popen = Popen
import furokuya, furokuya.__main__, furokuya.gui
from furokuya import cli, codec_fixer, ipc_service, license_export, luna, version, vndb_scanner

# Also true without a checkout, where there is no git to run.
if version._get_default_version.cache_info().currsize:
    raise SystemExit("the version was worked out at import")

subprocess.Popen = real
from furokuya import APP_VERSION, __version__, get_version
from furokuya.gui import APP_VERSION as in_the_window
from furokuya.version import APP_VERSION as in_the_module

print(APP_VERSION == __version__ == in_the_window == in_the_module == get_version(), bool(APP_VERSION))
"""


def test_importing_the_package_starts_no_git():
    """In a process of its own: here everything is imported already."""
    done = subprocess.run(
        [sys.executable, "-c", NO_GIT], cwd=Path(__file__).resolve().parents[1],
        capture_output=True, text=True, timeout=60,
    )
    assert (done.stdout, done.returncode) == ("True True\n", 0), done.stderr


# ------------------------------------------------------------------ an installed copy


def _git(folder, *args):
    subprocess.run(
        ["git", "-c", "user.name=Developer", "-c", "user.email=dev@example.invalid", "-c", "commit.gpgsign=false", *args],
        cwd=folder, check=True, capture_output=True,
    )


def _installed(tmp_path, source, commit="", release=""):
    """The package folder of a copy, with what install.sh records about ``source``."""
    package = tmp_path / "installed" / "furokuya"
    package.mkdir(parents=True, exist_ok=True)
    done = subprocess.run(
        [sys.executable, "-I", str(Path(version.__file__)), str(source), str(package / "build_info.json"), commit, release],
        capture_output=True, text=True,
    )
    assert done.returncode == 0, done.stderr
    return package


def test_an_installed_copy_knows_the_version_of_the_checkout_it_came_from(tmp_path):
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    _git(checkout, "init", "-q")
    for number in range(3):
        (checkout / "file").write_text(str(number))
        _git(checkout, "add", "file")
        _git(checkout, "commit", "-q", "-m", "x")
    package = _installed(tmp_path, checkout)
    assert get_version(package.parent) == get_version(checkout) == "0.2.2"
    head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=checkout, capture_output=True, text=True).stdout.strip()
    assert json.loads((package / "build_info.json").read_text())["commit"] == head

    (checkout / "file").write_text("changed")
    assert get_version(_installed(tmp_path, checkout).parent) == "0.2.2+modified"


def test_a_download_says_its_commit_and_counts_nothing(tmp_path):
    package = _installed(tmp_path, tmp_path, "1234567" + "a" * 33)
    assert get_version(package.parent) == f"{DEFAULT_VERSION}+g1234567"


def test_a_release_has_its_own_version(tmp_path):
    package = _installed(tmp_path, tmp_path, "1234567" + "a" * 33, "1.4.0")
    assert get_version(package.parent) == "1.4.0"
    assert json.loads((package / "build_info.json").read_text())["commit"].startswith("1234567")


def test_a_copy_of_unknown_origin_claims_nothing(tmp_path):
    package = _installed(tmp_path, tmp_path)
    assert json.loads((package / "build_info.json").read_text()) == {"version": DEFAULT_VERSION}
    for damaged in ("", "[1]", '{"version": 3}'):
        (package / "build_info.json").write_text(damaged)
        assert get_version(package.parent) == DEFAULT_VERSION


def test_a_checkout_does_not_read_the_record(tmp_path):
    package = _installed(tmp_path, tmp_path, "b" * 40)
    _git(package.parent, "init", "-q")
    (package / "x").write_text("x")
    _git(package.parent, "add", "furokuya/x")
    _git(package.parent, "commit", "-q", "-m", "x")
    assert get_version(package.parent) == "0.2.0"
