"""Build step: puts the files VNPM reads at run time into the package of a wheel.

They live beside the package in the repository and in a copy made by install.sh.
Everything else about the build is in pyproject.toml.
"""

from pathlib import Path

from setuptools import setup
from setuptools.command.build_py import build_py

ROOT = Path(__file__).resolve().parent

# File in the repository: its place in the package, where utils.py and gui/app_window.py look for it.
RUNTIME_FILES = {
    "vndb_steam_database.json": "vndb_steam_database.json",
    "assets/app_icon.png": "assets/app_icon.png",
}


class BuildWithRuntimeFiles(build_py):
    def _copies(self) -> dict:
        package = Path(self.build_lib) / "vnpatchmanager"
        return {str(package / inside): str(ROOT / name) for name, inside in RUNTIME_FILES.items()}

    def run(self) -> None:
        super().run()
        if getattr(self, "editable_mode", False):
            return  # it runs from the repository, where they are
        for target, source in self._copies().items():
            self.mkpath(str(Path(target).parent))
            self.copy_file(source, target)

    def get_outputs(self, include_bytecode: bool = True) -> list:
        copies = [] if getattr(self, "editable_mode", False) else list(self._copies())
        return super().get_outputs(include_bytecode) + copies


setup(cmdclass={"build_py": BuildWithRuntimeFiles})
