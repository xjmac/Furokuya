# Development

[CONTRIBUTING.md](../CONTRIBUTING.md) has the setup and the checks in short.

## Run it from the source

If you prefer to clone and develop locally:

```bash
# Clone repository
git clone https://github.com/xjmac/Furokuya.git
cd Furokuya

# Run local installer or start script
./install.sh
# or
./start.sh
```

`./start.sh` creates a repository-local `.venv`, installs the pinned runtime packages, and forwards any extra arguments to the app (for example `./start.sh --list`). Its own messages go to standard error, and stopping the script stops the app. It does not install pytest. A `.venv` that has every pinned package is left alone, also when you added others such as pytest. It is built again when a package is missing or has another version, or when the Python it was made with is gone. The new one is made beside the old one, so without internet the old one goes on working. Packages you had added are named and the old environment stays in `.venv.old`. `uv.lock` pins the runtime packages and the dev extra. `./start.sh`, `./install.sh` and the installed launcher all install the runtime versions pinned in `furokuya/requirements-lock.txt` (kept equal to `uv.lock` by a test) and do not need uv; [CONTRIBUTING.md](../CONTRIBUTING.md#setup) says how to refresh both. The lock pins versions, not hashes; `pip --require-hashes` is not used. The Python runtime download is unpacked into a temporary folder and moved into place, so an interrupted unpack does not leave a broken runtime behind. An installed copy keeps the version and the commit it was made from in `furokuya/build_info.json`: `0.2.0+g1234567` is a download of commit `1234567`, and `+modified` means that the source folder had changed files.

The installed launcher (`~/.local/share/furokuya/bin/furokuya`) checks a stamp file instead of importing the packages on every start. When the stamp is stale (for example after a SteamOS update removed the Python the environment was built on) it builds a new environment next to the old one and swaps only once the new one works. On SteamOS it always uses Furokuya's own Python runtime in `~/.local/share/furokuya/python-<release>`. Only one Furokuya repairs at a time; the others wait for it. Repair output goes to `~/.local/share/furokuya/furokuya.log`; if the repair cannot download what it needs (offline) and no working environment is left, a window says so. The daemon and commands such as `furokuya --list` open no window; they print the reason. The daemon of the user unit then tries again, first after 10 seconds and later every 10 minutes.

## IPC

`furokuya --daemon` lets a plugin for the Quick Access menu scan, patch and restore without the window.

`furokuya --daemon` (also `--service`) serves JSON-RPC 2.0 on a UNIX socket that only you can use: `$XDG_RUNTIME_DIR/furokuya/furokuya.sock`, or `~/.cache/furokuya/furokuya.sock` without a runtime folder. `install.sh` sets it up as a user service. [docs/IPC.md](IPC.md) is the whole contract: the socket, every method, result and error.

The Quick Access plugin that uses it lives in the standalone local project `decky-vnpm`, which is not published as a GitHub repository.

### Jobs and the daemon

- Cancel works until a job begins to change its game. After that it runs to the end.
- Time limits are fixed defaults in code: 4 hours for apply and restore, 15 minutes for a scan, 5 minutes for `fix_codecs`, 10 minutes for applying Steam changes. They are not settings.
- After a timeout no new job starts until the timed-out thread has finished.
- The user unit's `TimeoutStopSec` is a fixed number kept in step with the job limits by a test. Raise it if a job limit is raised.
- A joined IPC caller may receive a scan that began just before it arrived. The offline window is a fixed 120 s (a manual Scan bypasses it). Luna, non-Steam add/remove and `fix_codecs` still use the full scan afterwards. `restore_backup` and `restore_via_steam` refresh patches once per job.
- The Decky plugin is a separate project and still has to use the newer parts of the contract. [docs/IPC.md](IPC.md) lists them under "Job methods".

## Project structure

```text
Furokuya/
├── furokuya/           # Core application package
│   ├── qt/                   # The window: Python for what it knows and does, qml/ for what it shows
│   ├── gui/                  # The old window, no longer supported (furokuya --tk), and the fonts and pictures of both
│   ├── controller_manager.py # Gamepad listener and button layouts
│   ├── cli.py                # furokuya entry: GUI, --list, --daemon, VNDB, licenses
│   ├── ipc_service.py        # JSON-RPC daemon and job queue
│   ├── patch_execution.py    # Staging apply, confinement, Proton, Steam verify
│   ├── backup_manager.py     # Save-safe restore and interrupted-swap recovery
│   ├── backup_choice.py      # Which backup a patch saves first, and what to ask
│   ├── swap_recovery.py      # Puts a game back that a crash left without its folder
│   ├── tree_files.py         # Flush, permissions and deletion of whole folders
│   ├── left_copies.py        # Moved files and earlier copies, for the game page
│   ├── disk_space.py         # Whether a patch or restore fits on the drives
│   ├── install_lock.py       # One action per game, across processes
│   ├── steam_app_state.py    # Whether Steam is working on a game
│   ├── save_paths.py         # Which files count as the player's saves
│   ├── save_places.py        # Finds the folders a game saves into
│   ├── saves.py              # Backups of saves, and the way back to one
│   ├── running_game.py       # Programs that use a game folder right now
│   ├── install_folder.py     # Shared or confirmed folders of non-Steam games
│   ├── non_steam_manager.py  # shortcuts.vdf registration
│   ├── codec_fixer.py        # Proton video codec fixes
│   ├── video_files.py        # Microsoft's video files through protontricks, with undo that keeps saves
│   ├── license_export.py     # --export-licenses and scripts/convert_offline.py
│   ├── luna.py               # Optional LunaTranslator download, wrapper, and launch
│   ├── steam_play.py         # Asks Steam to start a game
│   ├── started_games.py      # Which games run right now, and how one is ended
│   ├── steam_compat.py       # Changes the Proton version of a game in Steam, with undo
│   ├── game_starter.py       # The starter in the launch options, and what each game is started with
│   ├── launch_parts.py       # What each part of the launch options does, in plain words
│   ├── error_log.py          # The file to share when a game goes wrong, without names and folders
│   ├── game_fixes.py         # Which fix to try next when a game does not run right, and what was tried
│   ├── steam_launch_options.py  # Confirm-gated Steam LaunchOptions edits
│   ├── launch_option_words.py   # Finds the wrappers in launch-option text
│   ├── steam_scanner.py      # Steam library and game manifest detection
│   ├── steam_addons.py       # Which DLC belongs to which game, and what starts a game, from Steam's own files
│   ├── novel_parts.py        # Which entries of the library share one cover
│   ├── vndb_scanner.py       # VNDB database matching and metadata lookup
│   ├── novel_search.py       # Searching VNDB, and the novel chosen for a non-Steam game
│   ├── titles.py             # The names of a visual novel, and which one a game gets
│   ├── vndb_details.py       # Developer, release, length, engine and synopsis for the game page
│   ├── patch_repository.py   # Local and SMB patch discovery
│   ├── places.py             # Where the file picker looks, and the folders it suggests
│   ├── game_files.py         # Which file in a folder starts the game
│   ├── game_engine.py        # The engine of a game, going by its files
│   ├── game_search.py        # Finds games in the folders of the user
│   ├── patch_titles.py       # Which game the name of a patch means
│   ├── patch_manifest.py     # Reads and checks patch.json
│   ├── scan_status.py        # How a scan ended, in words for the user
│   ├── grid_art.py           # The files of one app in Steam's grid folder
│   ├── file_lock.py          # One Furokuya process at a time, with a time limit
│   ├── pictures.py           # Limits and checks for every downloaded or opened picture
│   ├── steamgriddb_client.py # SteamGridDB, and why it did not answer
│   ├── cover_art_manager.py  # Local caching and fetching of game cover art
│   ├── archive_types.py      # The archive types Furokuya unpacks
│   ├── patch_layout.py       # Where the files of an archive belong in the game
│   ├── inno_setup.py         # Recognises Inno Setup installers and downloads innoextract
│   ├── installed_names.py    # Finds a game's file without regard to case
│   ├── proton_builds.py      # Which Proton build an installer runs with
│   ├── wine_processes.py     # The programs in a Proton prefix
│   ├── tool_output.py        # A short reason from the output of 7z, innoextract and Proton
│   ├── config_manager.py     # config.json, its backup and its recovery
│   ├── safe_write.py         # Atomic file replacement and bounded backups
│   ├── steam_guard.py        # No Steam file is written while Steam runs; the queue of waiting changes
│   ├── steam_live.py         # Adds and removes games through the Steam that runs, which writes its files itself
│   ├── exe_icon.py           # The icon inside a Windows program, for its shortcut
│   ├── steam_connection.py   # Turns Steam's debugging connection on and off for steam_live.py
│   ├── steam_files.py        # The one way to change localconfig.vdf and shortcuts.vdf
│   ├── steam_paths.py        # Which Steam install and which account is used
│   ├── shortcuts_vdf.py      # Reads and writes shortcuts.vdf
│   ├── origin.py             # Japanese or Western, by the original language on VNDB
│   ├── steamos_helper.py     # Game Mode, the on-screen keyboard and opening links
│   ├── qr.py                 # QR codes for links in Game Mode
│   ├── launch_notice.py      # The window that says why an installed Furokuya cannot start
│   ├── updater.py            # Finds a newer release and runs its installer
│   ├── update_window.py      # Stands in for the window while an update is put in place
│   ├── version.py            # Version from git or build_info.json
│   ├── types.py              # Types of the records the modules share
│   ├── exceptions.py         # Furokuya's own errors
│   ├── utils.py              # Small shared helpers
│   └── requirements-lock.txt # Pinned runtime packages for install.sh and start.sh
├── scripts/                  # add_to_steam.py, make_vndb_list.py, refresh_vndb_list.py and license helpers
├── tests/                    # Automated unit and integration tests
├── docs/IPC.md               # JSON-RPC socket contract for furokuya --daemon
├── docs/PATCH_JSON.md        # How to write a patch.json
├── docs/INNOEXTRACT.md       # Where innoextract comes from and how it was checked
├── docs/GUIDE.md             # User guide: every feature and limit
├── docs/COMMANDS.md          # The command line
├── docs/DEVELOPMENT.md       # This page
├── docs/pictures/            # The pictures of the readme
├── install.sh                # User install into ~/.local/share/furokuya/venv
├── uninstall.sh              # Remove the app, venv, and Steam shortcuts
├── start.sh                  # Dev launcher; creates .venv from the pinned package list
├── pyproject.toml            # Package metadata, furokuya script, dev extra
├── setup.py, MANIFEST.in     # Put the offline VNDB list and the window icon into a wheel
├── vndb_steam_database.json  # Offline list of visual novels from VNDB
├── assets/                   # Icon and Steam art of Furokuya itself
├── typings/                  # Types of CustomTkinter, for the old window
├── uv.lock                   # Pinned runtime and dev dependencies
├── requirements.txt          # Runtime dependencies as ranges, for pip users
├── furokuya.py         # Main entry point script
├── LICENSE                   # GNU General Public License, version 3
└── README.md                 # The short start page
```

## The window

`furokuya/qt/app.py` starts Qt and loads `qml/Main.qml`. `Host` in `window.py` is the window for the rest of the code: it has the pages, the jobs and the status line. These rules keep it smooth:

- QML shows and moves things, Python decides. A page in Python has a list of parts, and QML draws those that are in sight.
- A list changes row by row (`rows.py`), so what stays on the screen is not built again.
- Everything slow runs in a thread of its own. Such a thread reaches the window only through `Host.run_on_main_thread` or `Host.to_window.send`.
- A method that is connected to a signal needs `@Slot`. Python's garbage collector runs only in the window's thread, and while nothing moves (`collector.py`).
- Lists are moved with `Glide`, never by setting `contentY`. In QML, `asynchronous: true` is only for pictures with a `file:` address.
- A warning from QML is an error in the tests.
- `furokuya/qt` uses nothing from `furokuya/gui`, which can go without it.
- `launch_notice.py` and `update_window.py` are small Tk windows on purpose. They appear when the packages are broken or being replaced.

In Game Mode the window uses X11, which gamescope expects. On a desktop Qt chooses between Wayland and X11, and `QT_QPA_PLATFORM` overrides both.

## Tests

`./start.sh` creates `.venv` with the runtime packages pinned in `furokuya/requirements-lock.txt`. That environment does not include pytest. `./install.sh` uses `~/.local/share/furokuya/venv` and also does not include pytest.

Install the `dev` extra (pytest, pytest-cov, pytest-xdist, ruff, mypy, pyright and setuptools), then run the suite with the same interpreter, Python 3.10 through 3.14:

```bash
python -m pip install -e ".[dev]"
python -m pytest tests/
```

The tests never touch your real home, Steam folders, Furokuya settings or network. The tests of the window in `tests/qt` need no display: Qt draws into memory there. A few tests open one of the small Tk windows (`launch_notice.py`, `update_window.py`) for a moment; without a display they are skipped. The old window (`furokuya/gui`, `furokuya --tk`) is no longer supported and has no tests, and the coverage leaves it out.

Add `-n 4` to run four tests at a time. That takes a few minutes instead of about a quarter of an hour.

The other checks need no display:

```bash
ruff check .
mypy
pyright
```

Ruff uses the rules `E`, `F` and `W` on every Python file. pyright checks the whole package. mypy checks it too, except the old window (`furokuya/gui/`).

CI on Ubuntu 24.04 runs all of this for Python 3.10 through 3.14 with the locked packages of `uv.lock`. More jobs run the suite without any display, run it on Python 3.10 with the oldest packages `pyproject.toml` allows, and check the shell scripts. The whole package needs 80% line coverage, and `scripts/check_coverage.py` has a higher floor for most modules. Raise a floor when the coverage gets better; never lower one.

`scripts/check_privacy.py` (run by the git hooks) catches keys, SMB passwords, mount paths and private IPs. Its private-IP allowlist is a fixed set of placeholder addresses in the script; do not add real IPs. Game-title leaks cannot be found by pattern; only the owner's private blocklist catches them.

### Checks on a real Deck

Not testable here: Steam Input, gamescope, the Steam OSK, Game Mode `PATH`, suspend, a graphics chip. Check by hand:

- The window in Game Mode: it opens, fills the screen, and the library scrolls without stutter, also with many games and after a suspend.
- The same on the desktop, with Wayland and with a second screen that has another scale.
- Detecting a running LunaTranslator against a real process.
- Detecting that the game exited so Luna can be closed automatically (and a better game-exit signal under real Proton).
- How Steam fills `loginusers.vdf` `MostRecent` and `Timestamp`, and whether its modified time changes on each login (the Steam root and active-account choice depend on it).
- "Play" in Game Mode: Steam starts the game beside Furokuya and shows it, also for a non-Steam game.
- "Stop" with a real game: a native one, one with Proton, one from another shop and one with a launcher. "Play" comes back, and Steam no longer shows the game as running.
- In Game Mode, X on a game that is ready to patch opens its page with the confirm, and X on a patched one starts it.
- What "Exit game" in the Steam menu sends to Furokuya while a job runs, and how long Steam waits before it ends the program.
- X, Y, the triggers and the D-pad on PlayStation, Nintendo and Bluetooth pads, and on the Deck's own controls without Steam Input.
- The on-screen keyboard: it opens when you tap a field in Settings or on the page that adds a game and does not cover that field, it closes when the pad leaves the search box, and stays closed after the Steam menu was open.
- Dialogs, the page that adds a game and the artwork browser at the Deck's size: every button in sight, and long texts scroll with a finger and with the pad.
- The signs of a DualSense in the bottom bar, with a real one, connected directly and through Steam, also next to the buttons of a Steam Deck.

## Making a release

The window offers the newest release on GitHub that is not a draft or a pre-release. A tag alone is not enough.

1. Refresh the list of visual novels that comes with Furokuya: `python scripts/refresh_vndb_list.py`. An installed Furokuya fetches the list by itself, so this one is only for a first start without internet. The script takes the newest list from the branch `vndb-list` and changes nothing when that one is damaged. The workflow `vndb-list.yml` makes that list once a day from VNDB's API; never fetch it from query.vndb.org, which is for people only. Commit `vndb_steam_database.json` with the next step.
2. Set the new version in `DEFAULT_VERSION` in `furokuya/version.py` and in `pyproject.toml`, run `uv lock`, and give the "Unreleased" part of `CHANGELOG.md` the version and the date. Merge that.
3. Publish a release on GitHub from that commit on `main`, with a tag of the form `v0.3.0`. Any other form is refused by the window. Its description is shown in Settings as "What is new", without Markdown and cut after about 2,500 characters, so put the most important lines first.

An older Furokuya runs the `install.sh` of the new release. What they say to each other therefore stays the same: the variables `FUROKUYA_RELEASE`, `FUROKUYA_COMMIT` and `FUROKUYA_UPDATE_WINDOW`, the lines `@step TEXT` and `@ready`, and the answer `go`.

## Roadmap

Later work that is not in the current release:

- **File picker:** raise the limits of 400 entries and 120 pictures, and add type-to-filter.
- **Luna on a real Deck:** detect the game exiting so LunaTranslator can be closed automatically in `--steam-appid` mode.
- **Deck input:** map View/Select to quit, and extend drag scrolling beyond the library lists.
