"""The ways scripts/check_privacy.py is started: over the whole tree, before a commit, and on its message.

The private-looking values are invented and put together here, so that neither
the check nor the hooks find one in this file.
"""

import hashlib
import importlib.util
import os
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "check_privacy.py"
OWNER = "Exemplar" + "ius"
HOME = "/" + "Users" + "/"
SHARE = "/" + "mnt" + "/sampledisk"


@pytest.fixture
def check(tmp_path, monkeypatch, capsys):
    """Runs the script in a repository of its own. Returns the exit code and what it said."""
    for name in [name for name in os.environ if name.startswith("GIT_")]:
        monkeypatch.delenv(name)  # set when the tests run in a hook
    spec = importlib.util.spec_from_file_location("check_privacy_here", SCRIPT)
    script = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(script)
    monkeypatch.setattr(script, "IDENTITY_HASHES", {hashlib.sha256(OWNER.lower().encode()).hexdigest()})
    monkeypatch.chdir(tmp_path)
    subprocess.run(["git", "init", "-q"], check=True)

    def run(*args):
        monkeypatch.setattr(sys, "argv", ["check_privacy.py", *map(str, args)])
        code = script.main()
        return code, capsys.readouterr().err

    return run


def _add(name, text):
    path = Path(name)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    subprocess.run(["git", "add", "-f", name], check=True)


def test_a_clean_tree_passes_in_every_mode(check):
    _add("notes.txt", f"{HOME}user/games and {HOME}deck/games\n")
    Path("message").write_text("Add the notes\n", encoding="utf-8")
    assert check() == check("--staged") == check("--message", "message") == (0, "")


@pytest.mark.parametrize("mode", [[], ["--staged"]], ids=["tree", "staged"])
@pytest.mark.parametrize(
    "line, why",
    [
        (f"path = {HOME}sampleperson/games", f"real home path '{HOME}sampleperson'"),
        (f"path = {SHARE}/games", "real mount path"),
        (f"by {OWNER}", "private name or email"),
        (f"by {OWNER.upper()}.", "private name or email"),
    ],
)
def test_a_private_line_is_named_with_its_place(check, mode, line, why):
    _add("docs/notes.txt", f"first\n{line}\n")
    code, said = check(*mode)
    assert code == 1 and f"docs/notes.txt:2: {why}" in said and "PRIVACY.md" in said


@pytest.mark.parametrize("mode", [[], ["--staged"]], ids=["tree", "staged"])
@pytest.mark.parametrize("name", ["ROADMAP.md", "sub/.env", "my_steam" + "_games.txt", "all.dump", "old_licenses_dump_2.txt"])
def test_a_file_that_must_not_be_there_is_found_by_its_name(check, mode, name):
    _add(name, "harmless\n")
    code, said = check(*mode)
    assert code == 1 and f"{name}: forbidden personal/local file" in said


def test_the_hook_reads_what_is_committed_and_not_the_file_on_the_disk(check):
    private, clean = f"{HOME}sampleperson/games\n", "clean\n"
    _add("notes.txt", private)
    Path("notes.txt").write_text(clean, encoding="utf-8")
    assert check("--staged")[0] == 1 and check() == (0, "")
    _add("notes.txt", clean)
    Path("notes.txt").write_text(private, encoding="utf-8")
    assert check("--staged") == (0, "") and check()[0] == 1


def test_the_hook_looks_only_at_what_is_staged(check):
    _add("old.txt", f"{SHARE}/games\n")
    identity = ["-c", "user.name=Developer", "-c", "user.email=dev@example.invalid", "-c", "commit.gpgsign=false"]
    subprocess.run(["git", *identity, "commit", "-q", "-m", "old"], check=True)
    _add("new.txt", "clean\n")
    Path("untracked.txt").write_text(f"{SHARE}/games\n", encoding="utf-8")
    assert check("--staged") == (0, "")
    code, said = check()
    assert code == 1 and "old.txt:1" in said and "untracked" not in said


def test_a_binary_file_is_not_read(check):
    Path("picture.png").write_bytes(b"\0" + f"{SHARE}/games".encode())
    subprocess.run(["git", "add", "picture.png"], check=True)
    assert check() == check("--staged") == (0, "")


def test_the_name_of_the_owner_in_a_commit_message(check):
    Path("message").write_text(f"Fix the scan\n\nReported by {OWNER}\n", encoding="utf-8")
    code, said = check("--message", "message")
    assert code == 1 and "commit message" in said and OWNER not in said


def test_the_exit_code_reaches_the_hook(check):
    """The script itself, as the hooks and CI start it."""
    _add("notes.txt", f"{SHARE}/games\n")
    for mode in ([], ["--staged"]):
        ended = subprocess.run([sys.executable, str(SCRIPT), *mode], capture_output=True, text=True, timeout=30)
        assert ended.returncode == 1 and "notes.txt:1: real mount path" in ended.stderr
