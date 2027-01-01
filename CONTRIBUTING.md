# Contributing

## Setup

Python 3.10 through 3.14 can run the app and the tests.

```bash
git clone https://github.com/xjmac/Furokuya.git
cd Furokuya
python -m pip install -e ".[dev]"
```

`./start.sh` installs the runtime packages pinned in `furokuya/requirements-lock.txt` into a repository-local `.venv`. That environment does not include pytest. `./install.sh` uses `~/.local/share/furokuya/venv` and also does not include pytest.

`uv.lock` pins the runtime dependencies and the dev extra. `furokuya/requirements-lock.txt` has the same runtime versions for `./start.sh` and `./install.sh`, which do not need uv. A test fails when the two differ, so refresh them together. After a change of a range in `pyproject.toml` (put it into `requirements.txt` too), or to get newer versions:

```bash
uv lock
uv export --frozen --no-emit-project --no-hashes --no-annotate --no-header
```

Use `uv lock --upgrade` for newer versions. Then replace the packages in `furokuya/requirements-lock.txt` with what the second command prints, and keep the comment at its top. CI uses uv 0.13.1.

## Checks

```bash
python -m pytest tests/
ruff check .
mypy
pyright
```

- The tests of the window (`tests/qt`) need no display. Those of the old window are skipped without one. With one, they open windows on it; `xvfb-run -a python -m pytest tests/` keeps them out of sight.
- `-n 4` runs the tests four at a time, as CI does. Each worker then opens its windows on an Xvfb of its own, if that is installed.
- Ruff uses the rules `E`, `F` and `W` on every Python file.
- pyright checks the whole package. mypy checks it too, except the old window (`furokuya/gui/`).
- To see the coverage as CI does, run `python -m pytest -n 4 --cov=furokuya --cov-report=json --cov-fail-under=80 tests/` with a display, then `python scripts/check_coverage.py coverage.json`.
- LunaTranslator tests mock the GitHub releases API and never download the real zip. Those of innoextract never download it either.

CI runs these checks on Ubuntu 24.04 for Python 3.10 through 3.14. It also runs the tests without a display, runs them with the oldest packages `pyproject.toml` allows, and checks the shell scripts with `bash -n` and `shellcheck`.

## Commits

Write the subject as a plain imperative sentence that says what changes for the user, without a prefix or a full stop, for example `Look at the game again after the new copy is on the drive`.

In the body, say why: what went wrong before, for whom, and what happens now. Put one logical change in a commit, together with its test, and a line in [CHANGELOG.md](CHANGELOG.md) when users notice the change.

## Privacy

Read [PRIVACY.md](PRIVACY.md) before adding tests, fixtures, or docs. Use synthetic game titles and app ids, and placeholder paths such as `/home/deck/...`. Do not commit a Steam license dump, an owned-app list, a real home path, or a Steam account id.
