"""install.sh: a cut-off download does nothing, and another program's ~/.local/bin/furokuya stays."""

import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
INSTALL = (REPO / "install.sh").read_text(encoding="utf-8")


def _between(text: str, name: str) -> str:
    return text.split(f"# --- {name} ---\n", 1)[1].split(f"# --- end {name} ---", 1)[0]


def _bash(script: bytes, home: Path, tools: Path) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["bash"], input=script, env={"HOME": str(home), "PATH": f"{tools}:/usr/bin:/bin"},
        cwd=tools, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=30,
    )


def test_a_truncated_installer_does_nothing(tmp_path):
    home, tools, calls = tmp_path / "home", tmp_path / "tools", tmp_path / "calls.log"
    home.mkdir()
    tools.mkdir()
    # Nothing here may reach the network or build an environment.
    for tool in ("curl", "systemctl", "python3", "mkdir"):
        path = tools / tool
        path.write_text(f'#!/bin/sh\necho "{tool} $*" >> "{calls}"\nexit 1\n', encoding="utf-8")
        path.chmod(0o755)
    script = INSTALL.encode("utf-8").rstrip()
    line_ends = [index for index, byte in enumerate(script) if byte == ord("\n")]
    for cut in [*line_ends[::15], *range(line_ends[-1] - 3, len(script))]:
        _bash(script[:cut], home, tools)
    assert list(home.iterdir()) == []
    assert not calls.exists()


@pytest.mark.parametrize("existing", ["nothing", "own link", "own dead link", "a file", "a link elsewhere"])
def test_cli_link_replaces_only_its_own(tmp_path, existing):
    launcher = tmp_path / "furokuya-install" / "bin" / "furokuya"
    launcher.parent.mkdir(parents=True)
    launcher.write_text("#!/bin/sh\n", encoding="utf-8")
    link = tmp_path / "bin" / "furokuya"
    link.parent.mkdir()
    other = tmp_path / "other"
    other.write_text("other", encoding="utf-8")
    if existing.startswith("own"):
        link.symlink_to(launcher)
    elif existing == "a file":
        link.write_text("another program", encoding="utf-8")
    elif existing == "a link elsewhere":
        link.symlink_to(other)
    script = (
        f'set -e\nBIN_DIR="{link.parent}"\nLAUNCHER="{launcher}"\n'
        + _between(INSTALL, "link_starts_launcher") + _between(INSTALL, "furokuya_cli_link") + 'echo "$CLI_COMMAND"\n'
    )
    if existing == "own dead link":
        launcher.unlink()
    result = _bash(script.encode(), tmp_path, tmp_path)
    assert result.returncode == 0, result.stdout
    told = result.stdout.decode()
    if existing == "a file":
        assert link.read_text(encoding="utf-8") == "another program"
    elif existing == "a link elsewhere":
        assert link.resolve() == other
    else:
        assert link.readlink() == launcher and told.strip() == str(link)
        return
    assert "left alone" in told and told.splitlines()[-1] == str(launcher)


def test_both_scripts_use_the_same_ownership_check():
    uninstall = (REPO / "uninstall.sh").read_text(encoding="utf-8")
    assert _between(INSTALL, "link_starts_launcher") == _between(uninstall, "link_starts_launcher")


def test_both_scripts_recognise_a_running_furokuya_in_the_same_way():
    uninstall = (REPO / "uninstall.sh").read_text(encoding="utf-8")
    blocks = [_between(script, "own_processes") for script in (INSTALL, uninstall)]
    assert "wait_for_furokuya_to_close() {" in blocks[0] and blocks[0] == blocks[1]
