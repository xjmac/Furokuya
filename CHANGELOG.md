# Changelog

## Unreleased

- Uninstalling no longer leaves a dead VNPM shortcut or launch option in Steam. The script now really cleans Steam (its helper used to fail unnoticed), covers every Steam profile, and deletes nothing while Steam runs or while VNPM's shortcut cannot be removed. When something cannot be deleted it finishes the rest, exits with status 1 and lists what is left.
- The uninstaller keeps LunaTranslator's `userconfig` and `cache` unless you pass `--purge`, refuses unknown options, does not empty an install folder that is a link without asking, and leaves a `~/.local/bin/vnpm` of another program alone. So does the installer. A cut-off download of either script does nothing.
- Launch options: only VNPM's own LunaTranslator wrapper is removed, as a whole word. Options such as `bash "…/luna-launch" %command%` are left working and reported instead of being broken, and options that never had the wrapper are not touched.
- The LunaTranslator launch option is refused on Flatpak Steam, is added only for the active Steam account, and is never added when the wrapper is missing or LunaTranslator was removed in the meantime.
- In Game Mode, trying to remove LunaTranslator while it runs no longer clears every game's launch option later.
- VNPM no longer changes Steam's files while a Flatpak Steam runs. It did not notice that one before. "Exit Steam and apply" now closes the Steam that is really running, native or Flatpak.
- Steam's files are safer: VNPM checks right before each write that Steam is still closed and that nothing else changed the file, two VNPM processes can no longer overwrite each other's changes, a file that is a link stays a link, and a file VNPM could not write back without losing something is left alone. A shortcut that spells its fields differently is recognised instead of being added twice.
- Backups of Steam's files carry UTC time, a failed copy leaves no half backup, and the backup just made is never the one that is cleaned up.
- Changes made in Game Mode are no longer lost when Steam starts again at the wrong moment, when VNPM is stopped half-way, or when their file is damaged. They go only to the Steam account that made them, are applied in order, and never undo something newer. The daemon applies them within half a minute after Steam closes, not only when it starts. If one fails, the window always says so.
- After such changes were applied the library is read again and the message stays visible.
- Non-Steam games keep their saves: updating or replacing a shortcut no longer gives it a new id, after which Steam started the game with an empty Proton prefix. That also holds when its title changes. Shortcuts that older versions changed keep the id they have now; the README says where the old saves are.
- A non-Steam game is now known by the id Steam uses for it. For a game you added in Steam itself, the LunaTranslator option, the art and the video fix used to go to an id Steam does not know. Covers, art and patch files stored under the old id are taken over.
- Shortcuts are recognised by the path of their executable. VNPM asks before it replaces a different one, replaces only the one it showed, also when the change is applied later, and removes nothing when it cannot tell which one is meant.
- Only the non-Steam games of the Steam account in use are listed.
- "Launch with LunaTranslator" starts non-Steam games. It passed Steam an id that starts nothing.
- Steam libraries: a damaged list, a damaged entry or a missing drive no longer hides the games of the others, the older file format is read, and a Flatpak Steam is not mixed up with a native one. A game whose folder was deleted is shown as not installed.
- Adding a game: a catalogue title is used only when it clearly fits the folder's name (a folder called "Killing Game" became "NG"), and the window asks which file starts the game when several could.
- Steam art: a game that is added again gets its art back, removing one deletes its art in every format, and reinstalling VNPM keeps the art you picked for its own shortcut.
- A patch with a Windows installer uses the right Proton prefix for a non-Steam game, and does not run when the Steam folder is not found.
- The video fix changes the prefix the game uses and not an old one in another library, finds existing overrides in any spelling, keeps text that is not UTF-8, and never keeps a cut-off registry backup.
- For the Decky plugin: `app_id` of a non-Steam game is the id stored in its shortcut, and `add_shortcut` has the new fields `replace_exe` and `replace_appid_32`. See `docs/IPC.md`.
- The artwork browser no longer says "Applied" when the picture did not reach Steam because it is not known which account is in use. It says whether VNPM kept the picture for its own pages, and what to do.
- "Stop waiting" ends the wait for Steam at once and says that Steam may still close.
- The uninstaller stops the daemon before it cleans Steam, so the daemon cannot put anything back, and starts it again if nothing was deleted.
- For the Decky plugin: new fields `account`, `steam_root`, `waiting_for`, `failed` and `waiting`, and the method `steam_failures_dismiss`. See `docs/IPC.md`.
- Saves are safe from patches: a patch that ships save files never overwrites yours, and more save names are recognised (`Save Data`, `savegame`, `sav`, `UserData`, `*.sav`, LiveMaker, RPG Maker, NScripter). Art in folders such as `gui/save/` is no longer mistaken for saves.
- A restore keeps your version of original files you changed, linked save folders, and saves written while it runs. Files it moves are named in a dialog and in the daemon's `notes`.
- VNPM refuses to patch or restore while the game is running (`game_running` for daemon clients).
- Non-Steam games: the window asks once whether the folder holds only that game. Shared folders such as `Downloads` are refused. The daemon reports `game_folder_unconfirmed` or `game_folder_refused`.
- Backups now include the game's own links and empty folders, and files with unusual names can be restored. A folder that cannot be read, an empty game folder or a damaged backup list stops the action instead of losing files. Older backups still restore.
- A `.backup` folder that VNPM did not create is left alone, a game folder that is a link stays a link, and a patch file can no longer replace a game folder that holds files.
- Non-Steam shortcuts and their art go to the active Steam account only. The app's Add and Remove, and the installer's own VNPM shortcut, no longer write to every profile under the Steam folder. With several profiles and no recorded login, nothing is written and a message explains why.
- Steam grid art is replaced in place with no backup. A manual pick overwrites the grid file atomically (temporary file in the same folder, then rename). VNPM no longer creates `grid-backups`; folders left by earlier versions are not deleted.

- `start.sh` installs the pinned `requirements-lock.txt` like the installed launcher. The Python runtime download is unpacked into a temporary folder and moved into place, so an interrupted unpack no longer leaves a broken runtime.
- CI runs Ruff on `scripts/` too. The coverage floors for the Steam, config and Luna writers were raised to just under what the suite reaches (measured with pytest-cov in a local sandbox; CI may differ slightly).
- README and `docs/IPC.md` now state the known limits: restore keeps save folders and still deletes patch-added files you edited, `.vnpm-old-kept-*` folders can hold the only complete copy of a game and are never deleted, stale-build detection needs a readable `appmanifest`, a fresh backup after a Steam update may include files of a patch still applied, and Proton installers run against the game's real prefix (back up `compatdata` for that game if worried).
- A queued Steam change that fails for good when later applied with Steam closed, including an `add_shortcut` that meets a same-name shortcut, is reported and dropped. Redo it from VNPM.
- The daemon's `restore_via_steam` and `fix_codecs` do not confirm; the Decky plugin must ask first. The plugin (separate project) still has to use `cancel_job`, `config_warning`, `dismiss_config_warning`, restore warnings and `backup_build_mismatch`.
- Job time limits are fixed defaults (4 hours apply and restore, 15 minutes scan); cancel works only while a job waits for the install lock; no job starts after a timeout until the stuck thread ends.
- Tests should run under `xvfb-run`: a GUI test uses whatever display `DISPLAY` names.
- A later fix commit described a grid-folder hero copy as "fixed"; that breakage existed only in uncommitted work, not in the earlier commit.

- Optional LunaTranslator support: Settings can download the official x64 GitHub release on request, verify size and sha256, and install it under `~/.local/share/vnpm/lunatranslator/`. A game-page button launches through `~/.local/share/vnpm/bin/luna-launch`, and a confirm-gated per-game toggle can write a Steam launch option (with a timestamped config backup). LunaTranslator is GPLv3, not bundled, and not a VNPM dependency. Update keeps `userconfig`. Tests mock the network.
- The Decky Loader plugin moved to the standalone local project `decky-vnpm`. This repository keeps `vnpm --daemon` and documents the socket contract in `docs/IPC.md`.
- pyright checks the window and the cards. mypy still checks `patch_execution`, `backup_manager`, `ipc_service`, and `patch_repository`.
- The daemon accepts at most 64 waiting jobs. A further long call fails with `job queue is full` and is not stored. The job already running does not take one of those slots.
- `~/.cache/vnpatchmanager` is mode `0700`. If the daemon cannot set the socket to mode `0600`, it logs the failure and keeps listening.
- `uv.lock` pins the runtime dependencies and the dev extra. `./start.sh` and `./install.sh` still install the runtime ranges without uv. CI rejects a stale lock and installs the locked dev set.
- mypy checks `patch_execution`, `backup_manager`, `ipc_service`, and `patch_repository`. A patch with no source directory fails before the game tree is cloned. A missing patch app id uses the game record's app id.
- `7z` listings stop after 5 minutes and extracts after 15. An archive or unpacked tree over 100,000 files or 32 GiB is refused. The next apply removes a leftover `.vnpm-stage-*` directory beside that install. Backup creation logs its progress and the final file count.
- `.patch_applied.json` records the patch source path, the action list, and a sha256 of each source file. An older tracking file still marks the install patched. A matching file size and `ReadMe-Install Instruction.txt` do not.
- `config.json` is replaced through a temporary file. A crash mid-save leaves the previous settings. The file stays mode `0600`.
- Proton patch actions refuse a missing or relative Steam library path before the installer starts. The prefix is `<library>/steamapps/compatdata/<app id>`. A successful apply records `proton_action_ran` in `.patch_applied.json`.
- Docs now cover the full `.backup` copy inside the install, content directories named `save` or `saves`, Proton writes outside the install, leftover `.vnpm-stage-*` directories, `vnpm.log`, `config.json` mode `0600`, and `~/.local/share/vnpm/bin`.
