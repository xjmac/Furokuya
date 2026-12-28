<h1>
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="furokuya/gui/pictures/logo.png">
    <img src="assets/logo_light.png" alt="Furokuya" height="80">
  </picture>
</h1>

[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![Python 3.10+](https://img.shields.io/badge/python-3.10+-blue.svg)](https://www.python.org/downloads/)
[![Platform](https://img.shields.io/badge/platform-Linux%20%7C%20Steam%20Deck-informational.svg)]()

Furokuya (付録屋) is a free, lightweight patch manager for visual novels, designed to streamline patch installation, backups, and VNDB metadata syncing on **Linux** and **Steam Deck**. It does not sell, host or include games or patches.

> **Furokuya was called Visual Novel Patch Manager (VNPM) before.** To update from it, close it and Steam, then run the [installer](#-quick-start--installation). It moves your settings, patches, backups, LunaTranslator and Steam entry to the new name once. The command is `furokuya` now.

---

## ✨ Features

- **🎮 Automatic Steam Library Detection**
  - Scans Steam libraries across default paths, secondary storage, and microSD cards.
  - Full support for both native Linux Steam and Flatpak Steam installations. One library that is damaged or not mounted does not hide the others.
  - A game whose manifest is still there but whose folder is gone is shown as not installed.
  - Automatically identifies installed Visual Novels using `appmanifest` files and internal database matching.
  - The desktop window and Quick Access use one list. It also has every installed game Furokuya patched or backed up, so that it can be restored when VNDB no longer lists its patch. A Steam app appears when its VNDB record has `is_vn` and `has_18plus_en_patch`. A non-Steam shortcut of the Steam account in use appears when Furokuya added it, whatever its title, or when its normalized name is one of those titles. A patch file alone does not add a Steam game.

- **📖 VNDB Integration & Cover Art**
  - Matches Steam App IDs against VNDB (Visual Novel Database) metadata.
  - Automatically downloads and caches high-quality cover art and game information locally.
  - Steam grid art is written only to the active Steam account (the most recently logged-in one). When Steam does not say which one that is, nothing is written and the artwork browser says so. Automatic art fills empty slots only. Art you pick yourself replaces the existing grid file in place, with no backup: the new file is written to a temporary file in the same folder and renamed over the old one. Old `grid-backups` folders from earlier versions are left on disk for you to delete.

  - The settings "Adult pictures" and "Animated pictures" count for automatic downloads as well, from the moment they are changed. With adult art off, SteamGridDB is asked for safe pictures only, and VNDB covers rated above 1.3 of 2 for sexual content are left out; a cover without a rating is shown. Pictures Furokuya already has stay.
  - Art that is found by name belongs to a game of exactly that title. Capitals, punctuation, full-width letters and the name of an edition do not matter. Without such a title there is no automatic picture.

- **📁 Flexible Patch Sources (Local & SMB / Network Shares)**
  - Scan local directories or SMB network storage for patches.
  - Recursive search automatically pairs patch files/archives with your installed games, up to 10 folders deep.
  - A `patch.json` wins over a folder or archive Furokuya recognised by its name, wherever they are. Of two `patch.json` files for one Steam app id the first one counts, in the order of the folder names.
  - Names have to match the title of the game. Capitals, punctuation, words such as "patch", "R18", "Uncensor" or "English", version numbers and joined-up words (`SampleVN`) do not matter. Part numbers do, in any form (`Vol. 2`, `Part 2`, `II`, or just `2`): a patch for part 2 is never offered for part 1. A partial title does not match.
  - When a name still fits several games, Furokuya asks which one it is for and remembers the answer.
  - Supports standard archive formats (`.zip`, `.rar`, `.7z`, `.tar`, `.tar.gz`, etc.). `7z` listings stop after 5 minutes and extracts after 15. An archive, or the tree it unpacks, is refused when it has more than 100,000 files or more than 32 GiB, when it holds links, or when it needs a password.
  - Finds the files a patch replaces as Windows does, without regard to case: `Data.xp3` replaces `data.xp3`.
  - A `patch.json` says exactly what goes where, in several steps if needed. [docs/PATCH_JSON.md](docs/PATCH_JSON.md) has every key and an example of every step.

- **⚙️ Multi-Mode Patch Installer**
  - Direct file extraction & replacement for data/archive patches.
  - Wine/Proton execution support for Windows `.exe` patch installers. Proton runs only when the game record has an absolute Steam library path, and the prefix is `<library>/steamapps/compatdata/<app id>`. For a non-Steam game it is `compatdata/<id of the shortcut>` in Steam's own folder. When the Steam folder is not found, the installer does not run.
  - The installer runs with the Proton build Steam uses for the game: the one picked in the game's Properties, else the one that made its prefix, else Steam's default for all games, else the newest one installed. Furokuya waits for every program the installer starts, 15 minutes in all.

- **🛡️ Built-in Backup & Rollback System**
  - Applies a patch to a full clone of the install, writes the backup only after every action succeeds, then swaps that checked tree into place. Everything new is flushed to the drive before the swap, and the old tree is deleted only after it.
  - The first successful patch stores a full copy of the game in `.backup` inside the install, on the same disk. Rollback uses that copy and does not re-download the game. Uninstalling the game in Steam deletes the copy. A later Steam install is a clean game and can be patched again.
  - Restore builds a checked tree beside the install and swaps it in only after the staged hashes match.
  - Keeps your saves. A patch that ships save files never overwrites the ones you have, and a restore leaves them in place. See [Restore and backups](#restore-and-backups) for the names that count as saves.
  - Refuses to patch or restore while the game, or another program with a file or its working folder in the install, is running. A patch with a Windows installer is also refused while other programs run in the game's Proton prefix.
  - A failed copy, archive, or Inno action leaves the live install unchanged. A Proton or Wine installer is not confined and can write anywhere the user can write. Those outside writes stay if the swap is aborted.
  - Survives a crash or a power loss at any moment: the game is complete as it was before or as it is after. If the crash left the game without its folder, the next library scan, patch or restore puts it back.
  - Stopping the app while it is still staging can leave a `.furokuya-stage-*` directory beside the install. The next patch or restore of that game removes it.
  - Says before it starts when a drive is too full, with what is needed and what is free. A first backup needs room for a full copy of the game; a later patch mostly for itself, except on drives without hardlinks (exFAT) and for Windows installers. You can try anyway: if the drive does fill up, the game stays as it is.
  - Keeps the permissions of the game's files and folders. A launcher in a patch stays executable, but a patch never brings set-id bits or write access for everyone.
  - Does not patch or restore while Steam updates or checks the game.
  - A successful apply records the patch source path, the action list, and a sha256 of each source file in `.patch_applied.json`. An older tracking file, with none of those fields, still marks the install patched. A matching file size does not, and neither does `ReadMe-Install Instruction.txt`. Engine signature files such as `patch.rpa`, `adult.xp3`, and `patch.noa` still do.
  - Can ask Steam to validate the game's files when a local restore is not enough (Steam games only).

- **🎯 Non-Steam Shortcuts**
  - The installer adds Furokuya itself as a non-Steam game, with portrait, wide capsule, hero, and icon art. Installing again fills only art slots that are empty, so art you picked for it stays.
  - The app can also register a visual novel in Steam's `shortcuts.vdf`. The update is written to a temporary file and moved into place with `os.replace`. Steam rewrites `shortcuts.vdf` when it exits, so Furokuya writes it only while Steam is closed.
  - Steam names a game's Proton prefix (with its saves), art and settings after the id stored in the shortcut. Furokuya uses that id and keeps it when it updates or replaces a shortcut, also under a new title.
  - A shortcut is recognised by the path of its executable. If a different one has the same name or id, Furokuya shows it and asks before it replaces it, and it replaces only the one it showed.
  - "Add a game" asks for the game's folder first. The page after it shows the title, what VNDB knows about it, the cover and the file that starts the game, and each of them can be changed before the shortcut is made. When several files could start the game, Furokuya asks which one. A title from the catalogue is filled in only when the folder's name clearly fits one visual novel.
  - Removing a shortcut deletes its Steam art in every format. Adding the game again puts back the art Furokuya has in its cache.
  - Shortcuts and their art (Furokuya's own and the ones added from the app) go only to the active Steam account's profile, never to every profile under the Steam folder. Removing a shortcut also changes only that profile. If several profiles exist and Steam has not recorded which one logged in last, nothing is written and Furokuya asks you to log in to Steam with the account you play on and try again.

- **📱 Steam Deck & Touch-Friendly UI**
  - Modern, responsive dark UI built with CustomTkinter, including gamepad navigation in the desktop window.
  - The library shows what can be patched now first. The selected game fills the top of the window with its picture, its status and the button for the next step.
  - The bottom bar shows the keys, the buttons of an Xbox pad or Steam Deck, or the signs of a DualSense, whichever was used last. In Game Mode it always shows those of the pad.
  - Seamless operation in Steam Deck Desktop Mode, or launched via Game Mode as a non-Steam shortcut.

- **🔌 Game Mode Daemon**
  - `furokuya --daemon` lets a plugin for the Quick Access menu scan, patch and restore without the window. See [IPC](#ipc).

- **🎬 Codec Fixes**
  - Applies Proton video codec fixes for a game from the desktop window or from the daemon. The prefix in the Steam library that holds the game is used first; the message says so when only another library has one. The first run keeps a copy of the registry as `user.reg.furokuya_bak` in the prefix.

- **🌙 Optional LunaTranslator launch**
  - Settings can download the official x64 [LunaTranslator](https://github.com/HIllya51/LunaTranslator) release (GPLv3) on request, verify its size and sha256 digest, and store it under `~/.local/share/furokuya/lunatranslator/`. It is not bundled, not a Furokuya dependency, and is not downloaded until you ask.
  - A game page button starts the game and schedules LunaTranslator in that Proton prefix through `~/.local/share/furokuya/bin/luna-launch`. The button stays disabled until LunaTranslator is installed, protontricks is found, and a Proton prefix exists. Furokuya looks for `protontricks-launch` on `PATH` and in `~/.local/bin`, then for the protontricks Flatpak, and last where it found it before. It does not install protontricks. If the game then runs without LunaTranslator, the window says why.
  - A separate per-game toggle can write a Steam launch option after a confirm dialog. Furokuya copies the Steam config it is about to edit, keeps other launch-option text, and never adds a game to the library. The option is added only in the active Steam account's profile. It is refused on the Flatpak version of Steam, which cannot see Furokuya's folder; switching it off still works there.
  - An update keeps LunaTranslator's settings and history: its `userconfig` and `cache` folders, with the translation history, downloaded models and dictionaries, and logins (`cache/temp` and `cache/update*` are cleared). Removing it asks whether to keep or delete them; "Delete settings" deletes the history too. Settings you kept can be deleted later with the same button in Settings. Removal always clears Furokuya's wrapper from the launch options of every Steam profile. The wrapper file itself stays as a small stub that only starts the game, for a launch option that still names it.
  - An update or removal that was interrupted loses nothing: the next one brings the settings back first. When there are two versions of a file, the one in use stays and the other is kept in `~/.local/share/furokuya/lunatranslator-settings.furokuya-found`, and Furokuya says so. Furokuya does not update or remove a `lunatranslator` folder that you replaced with a link.

---

## 🚀 Quick Start & Installation

### 1. One-Line Installer for Steam Deck & Linux Desktop (Recommended)

In Desktop Mode on your Steam Deck or Linux PC, open a terminal (Konsole) and run:

```bash
curl -sSL https://raw.githubusercontent.com/xjmac/Furokuya/main/install.sh | bash
```

**What this does automatically:**
- ✅ Sets up an isolated environment in `~/.local/share/furokuya/` (**100% persistent across SteamOS system updates**).
- ✅ Adds **Furokuya** as a **Non-Steam Game in Steam Game Mode** with custom portrait capsule, wide capsule, hero banner, and app icon.
- ✅ Creates desktop and application menu launchers.
- ✅ Requires **zero sudo / root permissions**.

Good to know:

- It installs the newest commit on the `main` branch, not a numbered release. It asks GitHub which commit that is and checks that the archive it gets is of that commit. This finds a mixed-up or cut-off download. It does not prove who wrote the code: there is no signature, and the check trusts GitHub and the HTTPS connection. The Python runtime and 7-Zip are different: their SHA-256 is written in the script, and any other file is refused.
- Run it again to update. The new version is made complete beside the installed one, and only then takes its place. Without internet, or when something fails before that, the installed version stays as it was. An installation that is cut off while it swaps is finished the next time Furokuya starts. A 7-Zip and Python packages that are up to date are not downloaded again.
- Close Furokuya's window first; the installer waits for that, or stops when it has no terminal to ask in. It stops the daemon, which finishes its running job (that can take as long as the job), and starts it again.
- If something fails after the new version is in place, such as the Steam shortcut, the rest is still done, the script lists it and exits with status 1.

---

### 2. Manual / Development Installation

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

`./start.sh` creates a repository-local `.venv`, installs the pinned runtime packages, and forwards any extra arguments to the app (for example `./start.sh --list`). Its own messages go to standard error, and stopping the script stops the app. It does not install pytest. A `.venv` that has every pinned package is left alone, also when you added others such as pytest. It is built again when a package is missing or has another version, or when the Python it was made with is gone. The new one is made beside the old one, so without internet the old one goes on working. Packages you had added are named and the old environment stays in `.venv.old`. `uv.lock` pins the runtime packages and the dev extra. `./start.sh`, `./install.sh` and the installed launcher all install the runtime versions pinned in `furokuya/requirements-lock.txt` (kept equal to `uv.lock` by a test) and do not need uv; [CONTRIBUTING.md](CONTRIBUTING.md#setup) says how to refresh both. The lock pins versions, not hashes; `pip --require-hashes` is not used. The Python runtime download is unpacked into a temporary folder and moved into place, so an interrupted unpack does not leave a broken runtime behind. An installed copy keeps the version and the commit it was made from in `furokuya/build_info.json`: `0.2.0+g1234567` is a download of commit `1234567`, and `+modified` means that the source folder had changed files.

The installed launcher (`~/.local/share/furokuya/bin/furokuya`) checks a stamp file instead of importing the packages on every start. When the stamp is stale (for example after a SteamOS update removed the Python the environment was built on) it builds a new environment next to the old one and swaps only once the new one works. On SteamOS it always uses Furokuya's own Python runtime in `~/.local/share/furokuya/python-<release>`. Only one Furokuya repairs at a time; the others wait for it. Repair output goes to `~/.local/share/furokuya/furokuya.log`; if the repair cannot download what it needs (offline) and no working environment is left, a window says so. The daemon and commands such as `furokuya --list` open no window; they print the reason. The daemon of the user unit then tries again, first after 10 seconds and later every 10 minutes.

The installer puts `7z` and `innoextract` in `~/.local/share/furokuya/bin`. `innoextract` is part of this repository. It is the program of the official 1.9 release, unchanged; [how that was checked](tools/innoextract/ORIGIN.md). Settings, including an SMB password, are stored in `~/.config/furokuya/config.json` with mode `0600`. A save writes a temporary file in that directory, fsyncs it, and replaces `config.json`, so a crash mid-save leaves the previous settings. When the window or a daemon you started by hand has no terminal, its output is added to `~/.local/share/furokuya/furokuya.log`, which becomes `furokuya.log.1` once it is larger than 1 MiB. The daemon of the user unit writes to the journal (`journalctl --user -u furokuya`). Commands such as `furokuya --list` always print to where they were called from, so `furokuya --list > games.txt` works, and relative paths are those of the folder you are in. The desktop window names that log in the footer when its own output is not a terminal.

---

## 🗑️ Uninstallation

To cleanly remove Furokuya and its shortcuts:

```bash
curl -sSL https://raw.githubusercontent.com/xjmac/Furokuya/main/uninstall.sh | bash
```

Close Furokuya's window and exit Steam first (from Game Mode, switch to Desktop Mode). The uninstaller waits for an open window as the installer does. While Steam runs the uninstaller deletes nothing: run in a terminal it asks you to close Steam and checks again, and piped as above it stops and says so.

It stops the daemon (and starts it again if it has to give up before deleting anything), removes Furokuya's own shortcut from every Steam profile, clears LunaTranslator launch options, and then deletes the app. If the shortcut cannot be removed, nothing is deleted. If something else cannot be deleted, the rest is still done, the script exits with status 1 and lists what is left; run it again once that is fixed.

Left in place on purpose, and listed at the end:

- `~/.local/share/furokuya/bin/luna-launch`, if LunaTranslator was ever set up: a small stub, so a Steam launch option that still names it keeps starting the game.
- Furokuya's settings and cover art cache, and LunaTranslator's `userconfig` and `cache` under `~/.local/share/furokuya/lunatranslator/`. To delete these too, answer yes when asked, or pass `--purge` (`... | bash -s -- --purge`).
- Your Furokuya files, if `~/.local/share/furokuya` is a link to another folder: the script names that folder and only empties it when you agree in a terminal.
- `~/.local/bin/furokuya`, if it does not start this install.

---

## 📝 Behaviour notes and known limits

These are intended behaviours or accepted limits. Each is covered by the tests or was decided by the owner.

### Restore and backups

- Saves stay in place on restore. They are recognised by name, ignoring case: folders called `save`, `saves`, `savedata`, `savegame(s)`, `savefile(s)`, `saved games`, `sav` or `userdata` (also written with spaces, `_` or `-`), files ending in `.save`, `.sav`, `.lsv`, `.rpgsave` or `.rmmzsave`, RPG Maker's numbered `Save01.rvdata2`, `.rvdata`, `.rxdata` and `.lsd`, and NScripter's `save1.dat`, `envdata`, `NScrflog.dat`, `NScrllog.dat` and `kidoku.dat` directly in the game folder. A `save` folder below an art, sound or script folder, such as `gui/save/`, holds game files.
- Nothing of yours is deleted by a restore. A file that is not part of the game or the patch, and your version of an original file you changed, move to `.furokuya-moved-aside/<time>` in the game folder, and Furokuya names them. The same happens when a second patch replaces a file you changed after the backup.
- After a patch from an older Furokuya version, which did not record its files, a restore cannot tell the patch's files from yours. It then moves the patched files aside too; delete that folder once the game works.
- A file at a patch-added path that you edited later is still deleted on restore, like any other patch-added file. Saves are the exception.
- A game folder that is itself a link works; the link stays. The game's own links and empty folders are part of the backup.
- Furokuya uses only its own backups in `.backup`. Anything else a game keeps in there stays.
- For a non-Steam game, Steam only knows the executable, so Furokuya takes the folder around it. The window asks once whether that folder holds only this game. Shared folders are always refused: the home folder, system folders, whole drives, `Downloads`, `Desktop`, `Games`, Steam libraries, and folders that hold another game in your Steam library.
- A `.furokuya-old-kept-*` folder next to the install is a full earlier copy of the game and its saves. Furokuya keeps one when a patch or restore was cut short and it cannot tell which copy is the right one, so **it can be the only complete copy**. Start the game and check that your saves are there before you delete it; if something is missing, copy it from there first.
- The game page says how much room these copies, the `.furokuya-moved-aside` folders and an old copy that could not be deleted take. "What are they?" next to that explains each one. Furokuya does not delete them; do that in a file manager when you no longer need them.
- A backup that is damaged or incomplete is not used and not deleted. If the game is not patched, the next patch takes a new backup and moves the damaged one to `.furokuya-moved-aside`. If it is patched, Furokuya stops, because a new backup would not hold the original game: use Restore via Steam (install a game that is not from Steam again). Furokuya checks names and sizes before a patch, and every checksum before a restore.
- While a backup cannot be read, for example because its drive has errors, Furokuya neither patches nor restores the game, and the game page says so.
- If you restore an older backup over a Steam update anyway, Furokuya remembers that until Steam has repaired the game. A patch then keeps that backup and does not take the older files for the new version's.
- Stale-build detection needs a readable `appmanifest`. A backup taken before build ids were recorded has none, so it is never flagged.
- When a patch is still in the game but its backup is missing or from before a Steam update, the fresh backup Furokuya takes may include patched files. Furokuya warns, does not call that backup the original game, keeps the older backup in `.furokuya-moved-aside`, and does not offer "Restore backup" for it.
- Restore via Steam takes out what the patch added and moves other files that are not part of the game aside. After a Steam update it leaves files alone that the backup does not know. When Furokuya has no record of a patch, it moves files only if there is a clear sign of one; otherwise it names files that may be left. A backup without the original files stays in place until Steam has started, and is then moved aside.
- A game that Steam updates or checks right now is refused. When an update was cut off or paused, Furokuya asks first. An update that only waits stops nothing, and neither does a Steam manifest that cannot be read. After Restore via Steam, Furokuya waits until Steam has written that the game is ready, but no longer than two minutes, because Steam may not say that it is still checking.
- Daemon/IPC `restore_via_steam` and `fix_codecs` do not confirm. The Decky plugin must ask the user first. Fix video does not trigger a rescan because it does not change the game's library status.
- Clearing launch options in an unparseable file is a no-op: nothing is written, so no backup is made.
- After a Proton installer, or when it takes too long, Furokuya stops what is left of it. It stops the whole prefix only when no other program uses it. Without a `wineserver` next to Proton, only the installer and the programs it started are stopped, and this is logged.
- An installer that finishes without changing a file in the game folder counts as applied, because it may have changed only the registry. Furokuya says so; check in the game whether the patch works.
- Proton patch installers run against the game's real Proton prefix (no throwaway prefix). The game files are staged and protected, but an installer can still change the prefix (registry, fonts, runtimes). Back up `compatdata/<app id>` for that game first if that worries you.

### Steam changes

- A change queued while Steam runs (Game Mode) is applied once Steam is closed: by the daemon, which looks every 30 seconds, or by the window when it starts. An open window notices within half a minute what the daemon applied. It waits for the Steam account that was in use when you made it, except for switching LunaTranslator off or removing it, which covers every account.
- It stays queued until it worked. If it fails for good, it is dropped and the window says why the next time it is open; do the action again from Furokuya.
- Furokuya checks that Steam is closed and that the file has not changed right before it replaces a Steam file. If Steam starts in the instant after that check, a change can still be lost.
- A Steam file that Furokuya could not write back without losing something (text that is not UTF-8, the same entry twice) is left alone, and the message says so.
- "Stop waiting" while Furokuya waits for Steam to exit changes nothing, but Steam has already been asked to exit and may still close.
- A shortcut that gets a new title keeps the art it has, because its id stays the same. Pick other art in the artwork browser if it does not fit.
- Furokuya versions before this one gave a shortcut a new id each time they updated it. Such a shortcut keeps the id it has now. The id it had before is in the `shortcuts.vdf.furokuya-*.bak` files of that time, and its old prefix is still in `compatdata/<old id>` unless you deleted it.
- Only shortcuts of the Steam account in use are listed. When Steam does not say which account that is, the shortcuts of all accounts are.
- Two shortcuts with the same id share one Proton prefix and one set of art in Steam. Furokuya lists both, but art you pick for the second one does not show in Steam.
- Removing a shortcut is refused when several match and Furokuya cannot tell which one is meant. Remove the right one in Steam.
- A queued `add_shortcut` that meets a same-name shortcut is dropped and reported in the same way. Add it again from the desktop window and confirm the replace.
- Furokuya removes its LunaTranslator wrapper from a launch option only where the rest still works without it (`"…/luna-launch" %command%`, also after variables or a program such as `gamemoderun`). Anything else that names it, such as `bash "…/luna-launch" %command%`, is left as it is and named in the message. It keeps starting the game; edit it in the game's Properties in Steam.
- Removing LunaTranslator drops queued changes that would switch its launch option on.
- Backups of `shortcuts.vdf` and `localconfig.vdf` are kept beside them in Steam's `userdata/<id>/config` folder, the newest five of each. Their names end in the UTC time and `Z.bak`.
- Luna in `--steam-appid` mode keeps the prefix running, so Furokuya closes Luna only after you close it.
- The LunaTranslator button waits up to 20 minutes for the game to start (90 seconds when Steam does not run). After that the game runs without LunaTranslator and the window says so.
- A LunaTranslator download larger than 2 GiB is stopped.
- Furokuya recognises a running LunaTranslator by its command line, with the Linux path or the Windows path Wine shows (`Z:\…`), and by the program files it has open. That has not been tried against a real process.

### Jobs and the daemon

- Cancel works until a job begins to change its game. After that it runs to the end.
- Time limits are fixed defaults in code: 4 hours for apply and restore, 15 minutes for a scan, 5 minutes for Fix video, 10 minutes for applying Steam changes. They are not settings.
- After a timeout no new job starts until the timed-out thread has finished.
- The user unit's `TimeoutStopSec` is a fixed number kept in step with the job limits by a test. Raise it if a job limit is raised.
- A joined IPC caller may receive a scan that began just before it arrived. The offline window is a fixed 120 s (a manual Scan bypasses it). Luna, non-Steam add/remove and Fix video still use the full scan afterwards. `restore_backup` and `restore_via_steam` refresh patches once per job.
- The Decky plugin is a separate project and still has to use the newer parts of the contract. [docs/IPC.md](docs/IPC.md) lists them under "Job methods".

### Patch sources and VNDB

- A second patch goes on top of the first. Files of the first one that the second does not bring stay in the game, and Furokuya names them. If the two do not go together, restore the original files and apply the second one again.
- When a game holds two files whose names differ only in case, and the patch spells neither of them exactly, Furokuya cannot tell which one to replace and changes nothing. The same goes for a patch that holds two files for one file of the game.
- When Furokuya applies a patch, it follows links inside a local patch folder. One that leads out of the folder, back to its own folder or to nothing stops the action. On an SMB share the server may follow links by itself, and Furokuya does not see those. The search for patches follows no links to folders.
- Which game a patch is for: Furokuya looks at the installed games first, then at the others you own, then at all known ones. An exact title beats a similar one. When several games are left, or the number in the name is not in the title, the game's page asks "Choose its game" and the patch is offered to no game until you answer. "None of these games" is an answer too; Furokuya asks again when a game it did not ask about could fit. The answers are in `config.json` (`patch_choices`).
- A folder with several archives for one game: only the first is installed, and the game's page names the others. To install more than one, add a `patch.json`. Archives in pieces are found by their first piece; `.7z.001` pieces cannot be unpacked and are only mentioned.
- `Sample.part2.rar` without a `.part1.rar` beside it is the patch for part 2, or a piece whose first one is missing. Furokuya never picks a game for it by itself: it asks when you have a game it may be for, and otherwise says that a piece is missing.
- A `patch.json` that cannot be used is reported with its path and the reason. When it says which game it is for, Furokuya does not make up other steps for that folder. See [docs/PATCH_JSON.md](docs/PATCH_JSON.md#mistakes).
- When the patch folder or share cannot be read, Furokuya says why and goes on showing the patches it found before. When only some folders cannot be read, that goes for these. After a change of the folder or server nothing old is kept.
- "No patches found in …" also appears when a memory card or drive is missing but its empty folder is still there. Furokuya cannot tell the two apart.
- A scan stops after 20,000 folders (5,000 on a share) and says so. `lost+found`, `#recycle`, `@eaDir`, `$RECYCLE.BIN` and `System Volume Information` are left out.
- A scan gives up when a share does not answer for 30 seconds, and leaves it alone for two minutes. "Scan" tries it again at once.
- An SMB share needs a username. For a share without accounts, turn on "Guest login" where you enter the share. A guest login is not protected: nothing on that connection is signed, so another device on the network could change the files on their way. The server may be typed as `nas`, `\\nas` or `smb://nas`.
- A new SMB login is used at once, except while a patch is still copied with the old one; then Furokuya asks to try again in a moment.
- A patch or a step that brings no files is an error, and the game is not marked as patched.
- When an SMB share sends nothing for 60 seconds while a patch is copied, the job fails and the game is left untouched. Wake the NAS and try again.
- The bundled `innoextract` reads installers made with Inno Setup up to 6.0.5.
- Furokuya reads VNDB's whole list of Steam releases at most once a day (`--sync-vndb` does it at once). It makes the record of every game in it anew, so a patch that VNDB withdrew goes. Games that are not in the list keep their record. After 7 days without a new one a game is asked about by itself, 15 games per scan: unknown ones first, then the oldest. It is dropped only when VNDB does not know it two times in a row. While VNDB cannot be reached, the old record stays in use.
- An empty or damaged answer of VNDB does not count as a sync; the next scan tries again.
- A failed partial SMB copy relies on the temp-folder cleanup; the game is left untouched.
- "Keep the password out of logs" covers Furokuya's own messages only. `smbprotocol` debug logging is not scrubbed.
- UNC sources in status rely on `.patch_applied.json` and signature files only.
- The extract snapshot walks the whole patch-source cache on purpose, so files written through an escaping link anywhere in it are removed. The cache holds only the files a patch needs, so it is small.
- Payload records with source `.` copy and merge the whole matched payload folder (readmes included). An installer at the top of a flat folder copies that whole folder, because it may need its sibling files. `create_backup` re-hashes the working copy rather than reusing the source hashes.

### Desktop window and Steam Deck

- The GUI queue polls every 50 ms. A 500 ms poll broke GUI tests timed at 100 ms.
- Closing the window while a job runs asks first: "Keep open" or "Close when finished". The window then closes by itself, unless the job failed or Furokuya has a question or a note for you. There is no button that cuts a job off. SIGTERM, SIGINT (Ctrl-C) and SIGHUP also wait for the job. While Furokuya waits, a second SIGTERM or SIGINT ends it at once, if it comes at least a second after the first: a logout sends several signals together. SIGHUP never ends it at once.
- Every change in Settings is saved at once. The SteamGridDB key is saved when its field is left, also by closing the window. When a change cannot be saved, the window stays open and says so; the change counts until Furokuya closes.
- "Launch with LunaTranslator" does not count as a job: the window can be closed while the game runs.
- Closing the window while a change waits for Steam to exit names that change. Closing then drops it.
- A question on the game page ("Re-apply patch", "Restore backup" and so on) covers the whole window until you answer it. "Remove from Steam?" and "Which game is this patch for?" are asked on the page itself.
- The file picker shows at most 400 folders and 400 files of a folder, and only the newest 120 pictures. It has no type-to-filter (see Roadmap below). Its suggestions come from your home folder and the drives, three folders deep at most, and never from a network share.
- The name of a network share has to be typed: the SMB library Furokuya uses cannot ask a server for its shares.
- The Luna launch is blocked while Furokuya waits for Steam. With a link overlay open, the Luna project link and Get key are not reachable from the pad; B or A closes the overlay first.
- The Game Mode link QR uses a fixed mask (valid, no penalty scoring) and holds links up to about 270 bytes. The overlay still shows the address if a link is too long.
- The artwork browser gives Steam one picture at a time. Of several picks for the same slot the last one counts. Picks that wait are still applied after the browser is closed, but not after Furokuya is closed.
- The game page shows developer, release date, length and synopsis from VNDB. Furokuya asks for them when you open the page, or when you add a game whose title VNDB knows, sends only the VNDB id, and keeps the answer for 7 days. Spoilers in the synopsis are left out, and so is a line VNDB knows nothing about.
- On a desktop where no browser can be opened, a link is shown in a dialog so that you can copy it.
- When the settings of a network share are incomplete, Settings says below the folder what is missing.
- A picture may have up to 50 million pixels, and a download 25 MiB and one minute. Larger ones are refused.
- Animated SteamGridDB art has a video as its preview, which Furokuya cannot show. Its card has a placeholder until it has the focus.
- Two windows, or a window and the daemon, can save settings side by side: each save changes only what was changed in that process. When both change the same setting, the last one counts. A process that hangs with the settings locked is waited for three seconds.
- While a patch with a Windows installer runs, the bar on the page only shows that something happens: the installer does not say how far it is.
- Down past the last game, or Right past Settings, reaches "Dismiss" on the notice about a damaged settings file.
- The bottom bar names the keys or the buttons of the pad, whichever was used last. In Game Mode it always names those of the pad, and touching the screen does not change that.
- The meaning of a pad's buttons is read from the kernel. X and Y go by the letter on the pad, but by the place of the button on Sony and Nintendo pads: the left one is X. A pad that the kernel does not describe as a gamepad gets the numbers of an Xbox pad.
- Deck limits: View/Select is unmapped (no pad quit), and drag scrolling covers the library lists, long dialog texts and the pages with a column only.
- Still on the Tk thread: image decode and resize, finding Steam and checking whether it runs, when the window starts and before a change of Steam's files, and protontricks lookup for the Settings Luna status. The localconfig read cache keeps one entry per file for the session. Hidden cards are destroyed, not parked, so widening a filter builds them again. List rows are not geometry-cached. The search debounce stays at 60 ms.
- When every source says that it has no hero or no portrait cover for a game, Furokuya does not look again for 7 days. A new SteamGridDB key, a changed art setting or new Steam art is picked up only then, or when the marker (`*.hero-miss`, `*.header-only` in `~/.cache/furokuya/covers`) is deleted. A source that could not be reached or refused the key leaves no marker. A server that fails twice in a row is left alone for two minutes or until the next scan. The game page's own Steam hero search still runs.
- The Luna result file is plain on disk by design, readable only by its owner.

### Checks on a real Deck (after a run)

Not testable here: Steam Input, gamescope, the Steam OSK, Game Mode `PATH`, suspend. Check by hand:

- Detecting a running LunaTranslator against a real process.
- Detecting that the game exited so Luna can be closed automatically (and a better game-exit signal under real Proton).
- How Steam fills `loginusers.vdf` `MostRecent` and `Timestamp`, and whether its modified time changes on each login (the Steam root and active-account choice depend on it).
- In Game Mode, X opens the game page with its confirm.
- What "Exit game" in the Steam menu sends to Furokuya while a job runs, and how long Steam waits before it ends the program.
- X, Y, the triggers and the D-pad on PlayStation, Nintendo and Bluetooth pads, and on the Deck's own controls without Steam Input.
- The on-screen keyboard: it opens when you tap a field in Settings or on the page that adds a game and does not cover that field, it closes when the pad leaves the search box, and stays closed after the Steam menu was open.
- Dialogs, the page that adds a game and the artwork browser at the Deck's size: every button in sight, and long texts scroll with a finger and with the pad.
- The signs of a DualSense in the bottom bar, with a real one, connected directly and through Steam, also next to the buttons of a Steam Deck.

---

## ⌨️ Command Line

With the package installed, `furokuya` opens the CustomTkinter window. `python furokuya.py` does the same. `pyproject.toml` registers the `furokuya` console script as `furokuya:main`.

| Flag | Behavior |
|---|---|
| `--version`, `-V` | Print the version and exit |
| `--debug`, `-d` | Enable verbose debug logging |
| `--list`, `-l` | List detected visual novels and patch statuses without opening the window. Exit code 3: the patch folder could not be read, or not all of it, so patches can be missing in the list |
| `--daemon`, `--service` | Run the headless JSON-RPC daemon for the Quick Access plugin |
| `--sync-vndb` | Force-refresh the local VNDB database snapshot |
| `--export-licenses [FILE]` | Read Steam AppIDs from `FILE` (default `raw_licenses.txt`) and export the names Steam's local cache has for them |
| `--output-file`, `-o FILE` | Output path for `--export-licenses` (default `my_steam_games.txt` in the current folder). Only you can read the file |

`--list`, `--daemon`, `--sync-vndb` and `--export-licenses` go one at a time. Exit codes: `0` it worked, `1` it failed, `2` the command line has a mistake (the window never opens then), `12` Furokuya cannot make or use its folder in your home folder. Errors go to stderr. Without a display the window cannot open: `furokuya` says so in one line and exits with `1`; `--list`, `--daemon` and the other commands work. The codes of the daemon are in [docs/IPC.md](docs/IPC.md#start).

---

## IPC

`furokuya --daemon` (also `--service`) serves JSON-RPC 2.0 on a UNIX socket that only you can use: `$XDG_RUNTIME_DIR/furokuya/furokuya.sock`, or `~/.cache/furokuya/furokuya.sock` without a runtime folder. `install.sh` sets it up as a user service. [docs/IPC.md](docs/IPC.md) is the whole contract: the socket, every method, result and error.

The Quick Access plugin that uses it lives in the standalone local project `decky-vnpm`, which is not published as a GitHub repository.

---

## 🛠️ Project Structure

```text
Furokuya/
├── furokuya/           # Core application package
│   ├── gui/                  # CustomTkinter window, gamepad navigation, pages and dialogs
│   ├── controller_manager.py # Gamepad listener and button layouts
│   ├── cli.py                # furokuya entry: GUI, --list, --daemon, VNDB, licenses
│   ├── ipc_service.py        # JSON-RPC daemon and job queue
│   ├── patch_execution.py    # Staging apply, confinement, Proton, Steam verify
│   ├── backup_manager.py     # Save-safe restore and interrupted-swap recovery
│   ├── swap_recovery.py      # Puts a game back that a crash left without its folder
│   ├── tree_files.py         # Flush, permissions and deletion of whole folders
│   ├── left_copies.py        # Moved files and earlier copies, for the game page
│   ├── disk_space.py         # Whether a patch or restore fits on the drives
│   ├── install_lock.py       # One action per game, across processes
│   ├── steam_app_state.py    # Whether Steam is working on a game
│   ├── save_paths.py         # Which files count as the player's saves
│   ├── running_game.py       # Programs that use a game folder right now
│   ├── install_folder.py     # Shared or confirmed folders of non-Steam games
│   ├── non_steam_manager.py  # shortcuts.vdf registration
│   ├── codec_fixer.py        # Proton video codec fixes
│   ├── license_export.py     # --export-licenses and scripts/convert_offline.py
│   ├── luna.py               # Optional LunaTranslator download, wrapper, and launch
│   ├── steam_launch_options.py  # Confirm-gated Steam LaunchOptions edits
│   ├── launch_option_words.py   # Finds the wrapper in launch-option text
│   ├── steam_scanner.py      # Steam library and game manifest detection
│   ├── vndb_scanner.py       # VNDB database matching and metadata lookup
│   ├── vndb_details.py       # Developer, release, length and synopsis for the game page
│   ├── patch_repository.py   # Local and SMB patch discovery
│   ├── places.py             # Where the file picker looks, and the folders it suggests
│   ├── patch_titles.py       # Which game the name of a patch means
│   ├── patch_manifest.py     # Reads and checks patch.json
│   ├── scan_status.py        # How a scan ended, in words for the user
│   ├── grid_art.py           # The files of one app in Steam's grid folder
│   ├── file_lock.py          # One Furokuya process at a time, with a time limit
│   ├── pictures.py           # Limits and checks for every downloaded or opened picture
│   ├── steamgriddb_client.py # SteamGridDB, and why it did not answer
│   ├── cover_art_manager.py  # Local caching and fetching of game cover art
│   ├── archive_types.py      # The archive types Furokuya unpacks
│   ├── installed_names.py    # Finds a game's file without regard to case
│   ├── proton_builds.py      # Which Proton build an installer runs with
│   ├── wine_processes.py     # The programs in a Proton prefix
│   ├── tool_output.py        # A short reason from the output of 7z, innoextract and Proton
│   ├── config_manager.py     # config.json, its backup and its recovery
│   ├── safe_write.py         # Atomic file replacement and bounded backups
│   ├── steam_guard.py        # No Steam file is written while Steam runs; the queue of waiting changes
│   ├── steam_files.py        # The one way to change localconfig.vdf and shortcuts.vdf
│   ├── steam_paths.py        # Which Steam install and which account is used
│   ├── shortcuts_vdf.py      # Reads and writes shortcuts.vdf
│   ├── steamos_helper.py     # Game Mode, the on-screen keyboard and opening links
│   ├── qr.py                 # QR codes for links in Game Mode
│   ├── launch_notice.py      # The window that says why an installed Furokuya cannot start
│   ├── version.py            # Version from git or build_info.json
│   ├── types.py              # Types of the records the modules share
│   ├── exceptions.py         # Furokuya's own errors
│   ├── utils.py              # Small shared helpers
│   └── requirements-lock.txt # Pinned runtime packages for install.sh and start.sh
├── scripts/                  # add_to_steam.py and VNDB/license helpers
├── tests/                    # Automated unit and integration tests
├── docs/IPC.md               # JSON-RPC socket contract for furokuya --daemon
├── docs/PATCH_JSON.md        # How to write a patch.json
├── install.sh                # User install into ~/.local/share/furokuya/venv
├── uninstall.sh              # Remove the app, venv, and Steam shortcuts
├── start.sh                  # Dev launcher; creates .venv from the pinned package list
├── pyproject.toml            # Package metadata, furokuya script, dev extra
├── setup.py, MANIFEST.in     # Put the offline VNDB list and the window icon into a wheel
├── vndb_steam_database.json  # Offline list of visual novels from VNDB
├── assets/                   # Icon and Steam art of Furokuya itself
├── tools/innoextract/        # The bundled innoextract
├── typings/                  # Types of CustomTkinter for the type checks
├── uv.lock                   # Pinned runtime and dev dependencies
├── requirements.txt          # Runtime dependencies as ranges, for pip users
├── furokuya.py         # Main entry point script
├── LICENSE                   # MIT License
└── README.md                 # Project documentation
```

---

## 🧪 Running Tests

`./start.sh` creates `.venv` with the runtime packages pinned in `furokuya/requirements-lock.txt`. That environment does not include pytest. `./install.sh` uses `~/.local/share/furokuya/venv` and also does not include pytest.

Install the `dev` extra (pytest, pytest-cov, pytest-xdist, ruff, mypy, pyright and setuptools), then run the suite with the same interpreter, Python 3.10 through 3.14:

```bash
python -m pip install -e ".[dev]"
python -m pytest tests/
```

The tests never touch your real home, Steam folders, Furokuya settings or network. Tests that need a window are skipped when there is no display. With one, they open windows on it, which can take the focus while you work. `xvfb-run` keeps them out of sight:

```bash
xvfb-run -a python -m pytest tests/
```

Add `-n 4` to run four tests at a time. That takes a few minutes instead of about a quarter of an hour.

The other checks need no display:

```bash
ruff check .
mypy
pyright
```

Ruff uses the rules `E`, `F` and `W` on every Python file. pyright checks the whole package. mypy checks it too, except the window (`furokuya/gui/`).

CI on Ubuntu 24.04 runs all of this for Python 3.10 through 3.14 with the locked packages of `uv.lock`. More jobs run the suite without any display, run it on Python 3.10 with the oldest packages `pyproject.toml` allows, and check the shell scripts. The whole package needs 80% line coverage, and `scripts/check_coverage.py` has a higher floor for most modules. Raise a floor when the coverage gets better; never lower one.

`scripts/check_privacy.py` (run by the git hooks) catches keys, SMB passwords, mount paths and private IPs. Its private-IP allowlist is a fixed set of placeholder addresses in the script; do not add real IPs. Game-title leaks cannot be found by pattern; only the owner's private blocklist catches them.

---

## 🗺️ Roadmap

Later work that is not in the current release:

- **File picker:** raise the limits of 400 entries and 120 pictures, and add type-to-filter.
- **Luna on a real Deck:** detect the game exiting so LunaTranslator can be closed automatically in `--steam-appid` mode.
- **Deck input:** map View/Select to quit, and extend drag scrolling beyond the library lists.

---

## 📄 License

This project is licensed under the [MIT License](LICENSE) — see the LICENSE file for details.

The window's font, Zen Kaku Gothic New, is under the
[SIL Open Font License 1.1](furokuya/gui/fonts/OFL.txt). Furokuya copies it to `~/.fonts`,
and the uninstaller removes it from there. What Furoko says on the covers is drawn with parts of
Mochiy Pop One and Zen Maru Gothic, under the
[same license](furokuya/gui/pictures/furoko/OFL.txt).

Optional LunaTranslator support downloads the official binaries from
[HIllya51/LunaTranslator](https://github.com/HIllya51/LunaTranslator), which is GPLv3.
Furokuya does not vendor that project. The copy under `~/.local/share/furokuya/lunatranslator/`
is separate from this MIT-licensed tree.
