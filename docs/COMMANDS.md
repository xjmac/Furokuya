# Command line

With the package installed, `furokuya` opens the window. `python furokuya.py` does the same. `pyproject.toml` registers the `furokuya` console script as `furokuya:main`.

| Flag | Behavior |
|---|---|
| `--version`, `-V` | Print the version and exit |
| `--debug`, `-d` | Enable verbose debug logging |
| `--tk` | Open the old window, as it was up to 0.5.0. It stays until the new one has proven itself |
| `--list`, `-l` | List detected visual novels and patch statuses without opening the window. Exit code 3: the patch folder could not be read, or not all of it, so patches can be missing in the list |
| `--daemon`, `--service` | Run without a window and apply changes that wait for Steam to be closed. `install.sh` sets this up as the user service `furokuya.service` |
| `--sync-vndb` | Fetch the newest list of visual novels now |
| `--export-licenses [FILE]` | Read Steam AppIDs from `FILE` (default `raw_licenses.txt`) and export the names Steam's local cache has for them |
| `--output-file`, `-o FILE` | Output path for `--export-licenses` (default `my_steam_games.txt` in the current folder). Only you can read the file |

`--list`, `--daemon`, `--sync-vndb` and `--export-licenses` go one at a time. Exit codes: `0` it worked, `1` it failed, `2` the command line has a mistake (the window never opens then), `12` Furokuya cannot make or use its folder in your home folder. Errors go to stderr. Without a display the window cannot open: `furokuya` says so in one line and exits with `1`; `--list`, `--daemon` and the other commands work. `--daemon` also ends with `10` when another one runs and `11` when it is started as root, which it refuses.
