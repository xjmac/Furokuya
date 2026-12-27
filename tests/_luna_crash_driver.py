"""Updates or removes LunaTranslator again and again, each time killed one file operation later.

Its own process, because it forks: ``python -m tests._luna_crash_driver FOLDER ACTION NEXT``.
After each kill NEXT runs, and the user's settings and history must be there. Prints the number of steps.
"""

import os
import shutil
import subprocess
import sys
from pathlib import Path

from tests._luna_copies import APP, OWN, app_dir, install, killed_at, make_install, own_files, read, remove
from furokuya import luna

REPO = Path(__file__).resolve().parents[1]
ACTIONS = {"install": install, "remove": remove}


def uninstall(home: Path) -> None:
    done = subprocess.run(
        ["bash", str(REPO / "uninstall.sh")], env={"HOME": str(home), "PATH": f"{home}/tools:/usr/bin:/bin"},
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=60,
    )
    assert done.returncode == 0, done.stdout


def main() -> None:
    work, action, following = Path(sys.argv[1]), sys.argv[2], sys.argv[3]
    step, killed = 0, True
    while killed:
        step += 1
        home = work / f"step-{step}"
        share = home / ".local" / "share" / "furokuya"
        make_install(share)
        for name in ("systemctl", "curl"):
            stub = home / "tools" / name
            stub.parent.mkdir(exist_ok=True)
            stub.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
            stub.chmod(0o755)
        killed = killed_at(step, lambda: ACTIONS[action](share))
        for name in following.split("+"):
            uninstall(home) if name == "uninstall" else ACTIONS[name](share)
        found = own_files(share)
        assert found == OWN, f"after step {step}: {sorted(found)}"
        installed = following.endswith("install") and not following.endswith("uninstall")
        assert luna.luna_is_installed(share) is installed, f"after step {step}"
        if installed:
            assert (app_dir(share) / "LunaTranslator.exe").read_bytes() == b"MZ new"
            assert not (app_dir(share) / "files" / "plugin.dll").exists()
        else:
            assert read(luna.luna_install_dir(share)).keys() == {f"{APP}/{name}" for name in OWN}
        left = sorted(path.name for path in share.iterdir() if path.name.startswith("lunatranslator"))
        assert left == ["lunatranslator"], f"after step {step}: {left}"
        shutil.rmtree(home)
    print(f"{step - 1} steps")


if __name__ == "__main__":
    os.environ.pop("FUROKUYA_SHARE_DIR", None)
    main()
