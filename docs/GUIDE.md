# User guide

All the details of Furokuya. The [readme](../README.md) has the short version.

- [Install and update](#install-and-update)
- [Uninstall](#uninstall)
- [The library](#the-library)
- [Patches](#patches)
- [Restore and backups](#restore-and-backups)
- [Your saves](#your-saves)
- [Covers and descriptions](#covers-and-descriptions)
- [Games that are not from Steam](#games-that-are-not-from-steam)
- [Changes to Steam](#changes-to-steam)
- [The window and the Steam Deck](#the-window-and-the-steam-deck)
- [When a game doesn't run right](#when-a-game-doesnt-run-right)
- [Microsoft's video files](#microsofts-video-files)
- [LunaTranslator](#lunatranslator)
- [Licenses](#licenses)

Much of this describes intended behaviour or accepted limits. Each is covered by the tests or was decided by the owner.

## Install and update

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
- Run it again to get the newest commit, or use the [updates from the window](#updates-from-the-window). The new version is made complete beside the installed one, and only then takes its place. Without internet, or when something fails before that, the installed version stays as it was. An installation that is cut off while it swaps is finished the next time Furokuya starts. A 7-Zip and Python packages that are up to date are not downloaded again.
- The first installation downloads about 100 MB of Python packages and needs 700 MB of free space while it works. Most of that is Qt, which draws the window. An update downloads Qt again only when Furokuya needs a newer one.
- It needs a Linux with glibc 2.34 or newer, such as a current SteamOS, Ubuntu 22.04, Debian 12 or Fedora 35. When the system lacks something else that the window needs, the installer names it and changes nothing.
- Close Furokuya's window first; the installer waits for that, or stops when it has no terminal to ask in. It stops the daemon, which finishes its running job (that can take as long as the job), and starts it again.
- If something fails after the new version is in place, such as the Steam shortcut, the rest is still done, the script lists it and exits with status 1.

### Updates from the window

Settings has a section **Updates**. When a newer release of Furokuya is on GitHub, a yellow line in the window says so and leads there. "Update and restart" does the rest, also with a controller in Game Mode.

- Only numbered releases count, never the newest commit on `main`. If you ran the installer after the newest release, you may have a newer Furokuya than that, and then no update is offered.
- Furokuya downloads the installer of that release from GitHub and runs it. While the window is open, the new version is made complete beside the installed one. Until then you can cancel, and nothing is changed. Then the window closes, the new version is put in place, and Furokuya opens again.
- No game can be patched or restored meanwhile. A patch the daemon is working on is finished first.
- Furokuya asks GitHub at each start. You can turn that off there and look for an update yourself.
- What the installer said is in `~/.local/share/furokuya/update.log`.
- Steam keeps running, so new Steam pictures of Furokuya itself only come with the installer, run while Steam is closed.
- A copy that was not made by the installer, such as one started with `./start.sh`, cannot be updated this way.

### Files and settings

The installer puts `7z` in `~/.local/share/furokuya/bin`. `innoextract` is downloaded into the same folder the first time a patch needs it; [where it comes from](INNOEXTRACT.md). Settings, including an SMB password, are stored in `~/.config/furokuya/config.json` with mode `0600`. A save writes a temporary file in that directory, fsyncs it, and replaces `config.json`, so a crash mid-save leaves the previous settings. When the window or a daemon you started by hand has no terminal, its output is added to `~/.local/share/furokuya/furokuya.log`, which becomes `furokuya.log.1` once it is larger than 1 MiB. The daemon of the user unit writes to the journal (`journalctl --user -u furokuya`). Commands such as `furokuya --list` always print to where they were called from, so `furokuya --list > games.txt` works, and relative paths are those of the folder you are in. The desktop window names that log in the footer when its own output is not a terminal.

## Uninstall

To cleanly remove Furokuya and its shortcuts:

```bash
curl -sSL https://raw.githubusercontent.com/xjmac/Furokuya/main/uninstall.sh | bash
```

Close Furokuya's window and exit Steam first (from Game Mode, switch to Desktop Mode). The uninstaller waits for an open window as the installer does. While Steam runs the uninstaller deletes nothing: run in a terminal it asks you to close Steam and checks again, and piped as above it stops and says so.

It stops the daemon (and starts it again if it has to give up before deleting anything), removes Furokuya's own shortcut from every Steam profile, clears the launch options of LunaTranslator and of Furokuya's own starter, and then deletes the app. If the shortcut cannot be removed, nothing is deleted. If something else cannot be deleted, the rest is still done, the script exits with status 1 and lists what is left; run it again once that is fixed.

It also turns off [the connection to the running Steam](#changing-steam-while-it-runs) if Furokuya turned it on.

Left in place on purpose, and listed at the end:

- `~/.local/share/furokuya/bin/luna-launch`, if LunaTranslator was ever set up: a small stub, so a Steam launch option that still names it keeps starting the game. The same goes for `furokuya-launch` beside it, if you ever turned on "Japanese language and time".
- Furokuya's settings and cover art cache, and LunaTranslator's `userconfig` and `cache` under `~/.local/share/furokuya/lunatranslator/`. To delete these too, answer yes when asked, or pass `--purge` (`... | bash -s -- --purge`).
- Your Furokuya files, if `~/.local/share/furokuya` is a link to another folder: the script names that folder and only empties it when you agree in a terminal.
- `~/.local/bin/furokuya`, if it does not start this install.
- The [backups of your saves](#your-saves) in `~/.local/share/furokuya-saves`, also with `--purge`.

## The library

- Scans Steam libraries across default paths, secondary storage, and microSD cards.
- Full support for both native Linux Steam and Flatpak Steam installations. One library that is damaged or not mounted does not hide the others.
- A game whose manifest is still there but whose folder is gone is shown as not installed.
- Automatically identifies installed Visual Novels using `appmanifest` files and internal database matching.
- The desktop window and Quick Access use one list. It also has every installed game Furokuya patched or backed up, so that it can be restored when VNDB no longer lists it. Every Steam game with a page on VNDB appears, installed or not, with or without a known patch; one without says "No patch known". A DLC that only patches a game is left out. So is every other DLC whose game is in the list: Steam keeps its files in the folder of the game, so the game's patch, backup and Play button cover it. A non-Steam shortcut of the Steam account in use appears when Furokuya added it, whatever its title, or when its title is that of a visual novel VNDB knows on Steam. A patch file alone does not add a Steam game.
- In the window, games that share a page on VNDB have one cover, for example the chapters of one novel or two editions of it. Its page has a button for each. Each is still a game of its own, with its own patch, backup and folder. The filters count covers. `scan_games` lists every one of them.
- "Hide from library", at the top right of a game's page (Up with the pad), takes the game out of the library, also out of its searches and counts. While a game is hidden there is one more filter, "Hidden", at the end of the row. A cover for several games goes with all of them. "Show in library" puts a game back: on its page, with the button at the top of that filter, or with X. Hiding changes nothing in Steam, in the game or its patch, and Quick Access and `furokuya --list` still have the game. A non-Steam game you add again is shown again.
- Settings > Library has "All together", "Only Japanese", "Only Western" and "Separate libraries". Furokuya goes by the language a visual novel was written in, as VNDB knows it, not by its looks: an English one drawn like an anime is Western. Western means English and the other languages of Europe.
- The search in the library finds a game by its name, and its visual novel by its titles in every language, its aliases ("Funbag Fantasy" finds Kyonyuu Fantasy) and its number on VNDB.
- With only one kind, all others are left out, also Chinese and Korean ones, and the footer says how many. A game whose language is not known stays in the library. With separate libraries there is a row above the filters (Up twice with the pad), and "Other" has the Chinese and Korean ones and those whose language is not known. Search and filters look in the open library; when a search finds nothing there, it says which other library has a match. Quick Access and `furokuya --list` always have every game.
- Furokuya uses one patch per game. With one for each season of a game whose seasons are DLC, it asks which to use. To install several, put them in one folder with a `patch.json`.

## Patches

### Where patches come from

- Scan local directories or SMB network storage for patches.
- Recursive search automatically pairs patch files/archives with your installed games, up to 10 folders deep.
- A `patch.json` wins over a folder or archive Furokuya recognised by its name, wherever they are. Of two `patch.json` files for one Steam app id the first one counts, in the order of the folder names.
- Names have to match the title of the game. Capitals, punctuation, words such as "patch", "R18", "Uncensor" or "English", version numbers and joined-up words (`SampleVN`) do not matter. Part numbers do, in any form (`Vol. 2`, `Part 2`, `II`, or just `2`): a patch for part 2 is never offered for part 1. A partial title does not match.
- When a name still fits several games, Furokuya asks which one it is for and remembers the answer.
- Supports standard archive formats (`.zip`, `.rar`, `.7z`, `.tar`, `.tar.gz`, etc.). `7z` listings stop after 5 minutes and extracts after 15. An archive, or the tree it unpacks, is refused when it has more than 100,000 files or more than 32 GiB, when it holds links, or when it needs a password.
- Recognises installers (`.exe`) made with Inno Setup by what is in the file, and matches them with a game like archives. Furokuya unpacks them with `innoextract` instead of running them. The first time, it downloads that small program from its official release and checks it; without internet such a patch has to wait. An installer made with Inno Setup 6.3 or newer is run with Proton. Other programs are left alone: name them in a `patch.json`.
- Finds the files a patch replaces as Windows does, without regard to case: `Data.xp3` replaces `data.xp3`.
- A `patch.json` says exactly what goes where, in several steps if needed. [docs/PATCH_JSON.md](PATCH_JSON.md) has every key and an example of every step.

### How a patch is installed

- Direct file extraction & replacement for data/archive patches.
- An archive that packs the whole patch into a folder of its own, such as `Sample VN Patch 1.02/`, is installed without that folder when what is in it fits the game: a file or folder the game has too, or a data archive of the type that lies in the game folder. A readme beside that folder is left out. Otherwise everything is copied as it is packed, and Furokuya says so when all of it went into folders the game did not have. If an earlier version put such a patch one folder too deep, apply it again: the files move to the right place and the extra folder goes. For a step in a `patch.json` none of this happens.
- Wine/Proton execution support for Windows `.exe` patch installers. Proton runs only when the game record has an absolute Steam library path, and the prefix is `<library>/steamapps/compatdata/<app id>`. For a non-Steam game it is `compatdata/<id of the shortcut>` in Steam's own folder. When the Steam folder is not found, the installer does not run.
- The installer runs with the Proton build Steam uses for the game: the one picked in the game's Properties, else the one that made its prefix, else Steam's default for all games, else the newest one installed. Furokuya waits for every program the installer starts, 15 minutes in all.

### Limits

- A second patch goes on top of the first. Files of the first one that the second does not bring stay in the game, and Furokuya names them. If the two do not go together, restore the original files and apply the second one again.
- When a game holds two files whose names differ only in case, and the patch spells neither of them exactly, Furokuya cannot tell which one to replace and changes nothing. The same goes for a patch that holds two files for one file of the game.
- When Furokuya applies a patch, it follows links inside a local patch folder. One that leads out of the folder, back to its own folder or to nothing stops the action. On an SMB share the server may follow links by itself, and Furokuya does not see those. The search for patches follows no links to folders.
- Which game a patch is for: Furokuya looks at the installed games first, then at the others you own, then at all known ones. An exact title beats a similar one. When several games are left, or the number in the name is not in the title, the game's page asks "Choose its game" and the patch is offered to no game until you answer. "None of these games" is an answer too; Furokuya asks again when a game it did not ask about could fit. The answers are in `config.json` (`patch_choices`).
- A folder with several archives for one game: only the first is installed, and the game's page names the others. To install more than one, add a `patch.json`. Archives in pieces are found by their first piece; `.7z.001` pieces cannot be unpacked and are only mentioned.
- `Sample.part2.rar` without a `.part1.rar` beside it is the patch for part 2, or a piece whose first one is missing. Furokuya never picks a game for it by itself: it asks when you have a game it may be for, and otherwise says that a piece is missing.
- A `patch.json` that cannot be used is reported with its path and the reason. When it says which game it is for, Furokuya does not make up other steps for that folder. See [docs/PATCH_JSON.md](PATCH_JSON.md#mistakes).
- When the patch folder or share cannot be read, Furokuya says why and goes on showing the patches it found before. When only some folders cannot be read, that goes for these. After a change of the folder or server nothing old is kept.
- "No patches found in …" also appears when a memory card or drive is missing but its empty folder is still there. Furokuya cannot tell the two apart.
- A scan stops after 20,000 folders (5,000 on a share) and says so. `lost+found`, `#recycle`, `@eaDir`, `$RECYCLE.BIN` and `System Volume Information` are left out.
- A scan gives up when a share does not answer for 30 seconds, and leaves it alone for two minutes. "Scan" tries it again at once.
- An SMB share needs a username. For a share without accounts, turn on "Guest login" where you enter the share. A guest login is not protected: nothing on that connection is signed, so another device on the network could change the files on their way. The server may be typed as `nas`, `\\nas` or `smb://nas`.
- A new SMB login is used at once, except while a patch is still copied with the old one; then Furokuya asks to try again in a moment.
- A patch or a step that brings no files is an error, and the game is not marked as patched.
- When an SMB share sends nothing for 60 seconds while a patch is copied, the job fails and the game is left untouched. Wake the NAS and try again.
- `innoextract` reads installers made with Inno Setup up to 6.2. It takes out the files, but does nothing else the installer would do, such as renaming one. The one rename Furokuya knows is that of the first *Muv-Luv*'s Director's Cut patch, and it does that itself. It also leaves out the older `muvluv16.exe` of that patch, with which the 18+ content does not show. Furokuya says so after such a patch: check in the game whether it works. When the installer does not say plainly where its files belong, Furokuya changes nothing.
- An installer made with Inno Setup inside a zip, 7z, rar or tar is handled the same way, when the archive holds nothing else but its `.bin` files, readmes and pictures. When there are other files too, everything is copied into the game and Furokuya names the installer it did not run. When there are several installers, unpack the archive yourself and keep only the one you want. For a step in a `patch.json` none of this happens: the archive is only unpacked.
- Furokuya looks into at most 10 `.exe` files of a folder.
- Furokuya fetches the whole list of VNDB's Steam releases at most once a day (`--sync-vndb` does it at once). It comes from the `vndb-list` branch of Furokuya's repository, where GitHub makes it anew from VNDB's API once a day, so VNDB is not asked for it by every Furokuya. It makes the record of every game in it anew, so a patch that VNDB withdrew goes. Games that are not in the list keep their record. After 7 days without a new one a game is asked about by itself, 15 games per scan: unknown ones first, then the oldest. It is dropped only when VNDB does not know it two times in a row. While VNDB cannot be reached, the old record stays in use.
- An empty or damaged list, or one that is more than 7 days old, does not count as a sync; the next scan tries again.
- Settings > Advanced says when the list was last fetched. "Update now" fetches it at once. When it could not be fetched for two weeks, counted from the first failure, a yellow line in the window says so and leads there. Once followed, that line stays away until updating has worked again; Settings goes on saying it.
- A failed partial SMB copy relies on the temp-folder cleanup; the game is left untouched.
- "Keep the password out of logs" covers Furokuya's own messages only. `smbprotocol` debug logging is not scrubbed.
- UNC sources in status rely on `.patch_applied.json` and signature files only.
- The extract snapshot walks the whole patch-source cache on purpose, so files written through an escaping link anywhere in it are removed. The cache holds only the files a patch needs, so it is small.
- Payload records with source `.` copy and merge the whole matched payload folder (readmes included). An installer at the top of a flat folder copies that whole folder, because it may need its sibling files. `create_backup` re-hashes the working copy rather than reusing the source hashes.

## Restore and backups

### How it works

- Applies a patch to a full clone of the install, writes the backup, if you want one, only after every action succeeds, then swaps that checked tree into place. Everything new is flushed to the drive before the swap, and the old tree is deleted only after it.
- Before the first patch of a game, Furokuya asks which backup to save: none, a light one or a full one. It says how much space a full one needs and how much is free. For Steam games the suggestion is none, because Restore via Steam gets the original files back. For other games it is a light one: without a backup, only installing the game again undoes a patch. "Don't ask again" remembers the answer for that kind of game, and Settings > Backups changes it.
- A game that is patched already is not asked about, because its original files are gone. A backup that is there stays in use.
- A light backup holds only the original files that patches replaced or deleted, in `.backup` inside the install. On a drive with hardlinks (not exFAT) it is made without copying. A later patch adds its own files to it. A restore takes out what the patches added, puts the originals back and uses the backup up; everything else in the game stays as it is now. After a Steam update it cannot be restored, because the game would be a mix of two versions: use Restore via Steam, which also deletes it.
- A full backup is a copy of the game in `.backup` inside the install, on the same disk. Rollback uses that copy and does not re-download the game. Uninstalling the game in Steam deletes the copy. A later Steam install is a clean game and can be patched again.
- Restore builds a checked tree beside the install and swaps it in only after the staged hashes match.
- Keeps your saves. A patch that ships save files never overwrites the ones you have, and a restore leaves them in place. See [Restore and backups](#restore-and-backups) for the names that count as saves.
- Refuses to patch or restore while the game, or another program with a file or its working folder in the install, is running. A patch with a Windows installer is also refused while other programs run in the game's Proton prefix.
- A failed copy, archive, or Inno action leaves the live install unchanged. A Proton or Wine installer is not confined and can write anywhere the user can write. Those outside writes stay if the swap is aborted.
- Survives a crash or a power loss at any moment: the game is complete as it was before or as it is after. If the crash left the game without its folder, the next library scan, patch or restore puts it back.
- Stopping the app while it is still staging can leave a `.furokuya-stage-*` directory beside the install. The next patch or restore of that game removes it.
- Says before it starts when a drive is too full, with what is needed and what is free. A full backup needs room for a full copy of the game; other patches mostly for themselves, except on drives without hardlinks (exFAT) and for Windows installers. You can try anyway: if the drive does fill up, the game stays as it is.
- Keeps the permissions of the game's files and folders. A launcher in a patch stays executable, but a patch never brings set-id bits or write access for everyone.
- Does not patch or restore while Steam updates or checks the game.
- A successful apply records the patch source path, the action list, and a sha256 of each source file in `.patch_applied.json`. An older tracking file, with none of those fields, still marks the install patched. A matching file size does not, and neither does `ReadMe-Install Instruction.txt`. Engine signature files such as `patch.rpa`, `adult.xp3`, and `patch.noa` still do.
- Can ask Steam to validate the game's files when a local restore is not enough (Steam games only).

### Good to know

- Saves stay in place on restore. They are recognised by name, ignoring case: folders called `save`, `saves`, `savedata`, `savegame(s)`, `savefile(s)`, `saved games`, `sav` or `userdata` (also written with spaces, `_` or `-`), files ending in `.save`, `.sav`, `.lsv`, `.rpgsave` or `.rmmzsave`, RPG Maker's numbered `Save01.rvdata2`, `.rvdata`, `.rxdata` and `.lsd`, and NScripter's `save1.dat`, `envdata`, `NScrflog.dat`, `NScrllog.dat` and `kidoku.dat` directly in the game folder. A `save` folder below an art, sound or script folder, such as `gui/save/`, holds game files.
- Nothing of yours is deleted by a restore. With a full backup, a file that is not part of the game or the patch, and your version of an original file you changed, move to `.furokuya-moved-aside/<time>` in the game folder, and Furokuya names them. The same happens when a second patch replaces a file you changed after the backup.
- After a patch from an older Furokuya version, which did not record its files, a restore cannot tell the patch's files from yours. It then moves the patched files aside too; delete that folder once the game works.
- A file at a patch-added path that you edited later is still deleted on restore, like any other patch-added file. Saves are the exception.
- A game folder that is itself a link works; the link stays. The game's own links and empty folders are part of the backup.
- Furokuya uses only its own backups in `.backup`. Anything else a game keeps in there stays.
- For a non-Steam game, Steam only knows the executable, so Furokuya takes the folder around it. The window asks once whether that folder holds only this game. Shared folders are always refused: the home folder, system folders, whole drives, `Downloads`, `Desktop`, `Games`, Steam libraries, and folders that hold another game in your Steam library.
- A `.furokuya-old-kept-*` folder next to the install is a full earlier copy of the game and its saves. Furokuya keeps one when a patch or restore was cut short and it cannot tell which copy is the right one, so **it can be the only complete copy**. Start the game and check that your saves are there before you delete it; if something is missing, copy it from there first.
- The game page says how much room these copies, the `.furokuya-moved-aside` folders and an old copy that could not be deleted take. "What are they?" next to that explains each one. Furokuya does not delete them; do that in a file manager when you no longer need them.
- A backup that is damaged or incomplete is not used and not deleted. If the game is not patched, the next patch moves the damaged one to `.furokuya-moved-aside`, and takes a new one if you want a backup. If it is patched, Furokuya stops, because a new backup would not hold the original game: use Restore via Steam (install a game that is not from Steam again). Furokuya checks names and sizes before a patch, and every checksum before a restore.
- While a backup cannot be read, for example because its drive has errors, Furokuya neither patches nor restores the game, and the game page says so.
- If you restore an older backup over a Steam update anyway, Furokuya remembers that until Steam has repaired the game. A patch then keeps that backup and does not take the older files for the new version's.
- Stale-build detection needs a readable `appmanifest`. A backup taken before build ids were recorded has none, so it is never flagged.
- When a patch is still in the game but its backup is missing or from before a Steam update, a fresh backup (with the setting "Full backup") may include patched files. Furokuya warns, does not call that backup the original game, keeps the older backup in `.furokuya-moved-aside`, and does not offer "Restore backup" for it.
- Restore via Steam takes out what the patch added and moves other files that are not part of the game aside. After a Steam update it leaves files alone that the backup does not know. When Furokuya has no record of a patch, it moves files only if there is a clear sign of one; otherwise it names files that may be left. A backup without the original files stays in place until Steam has started, and is then moved aside.
- A game that Steam updates or checks right now is refused. When an update was cut off or paused, Furokuya asks first. An update that only waits stops nothing, and neither does a Steam manifest that cannot be read. After Restore via Steam, Furokuya waits until Steam has written that the game is ready, but no longer than two minutes, because Steam may not say that it is still checking.
- Daemon/IPC `restore_via_steam` and `fix_codecs` do not confirm. The Decky plugin must ask the user first. `fix_codecs` does not trigger a rescan because it does not change the game's library status.
- Clearing launch options in an unparseable file is a no-op: nothing is written, so no backup is made.
- After a Proton installer, or when it takes too long, Furokuya stops what is left of it. It stops the whole prefix only when no other program uses it. Without a `wineserver` next to Proton, only the installer and the programs it started are stopped, and this is logged.
- An installer that finishes without changing a file in the game folder counts as applied, because it may have changed only the registry. Furokuya says so; check in the game whether the patch works.
- Proton patch installers run against the game's real Proton prefix (no throwaway prefix). The game files are staged and protected, but an installer can still change the prefix (registry, fonts, runtimes). Back up `compatdata/<app id>` for that game first if that worries you.

## Your saves

"Saves" on the page of an installed game shows the backups of its saves, makes one, and goes back to one. This is about what you saved in the game, not about the backup of the game's own files before a patch. Only the new window has it.

### Backups

- After you close a game, Furokuya backs up its saves when one has changed. This works wherever you started the game, as long as Furokuya's window is open. What you played while it was closed is backed up about ten seconds after its next start: Proton writes its registry when a game ends, and Steam notes when it last started one. The first start with this function leaves out what you played before. "Back up after playing" turns it off for one game.
- "Back up now" makes one at any time. If the game writes while Furokuya copies, it starts again, and says so when the game does not stop writing.
- Of the backups after playing the newest 10 stay. So do the newest 10 that were made before a restore. Those you made yourself are never deleted.
- They are in `~/.local/share/furokuya-saves/<number of the game>/`, a folder of their own beside Furokuya's. Updating or uninstalling Furokuya, or removing the game, leaves them alone. Each has the plain files in `files` and a list with their checksums in `backup.json`, so you can also copy them back by hand. A file that did not change takes no room a second time. When you no longer want them, delete them in a file manager.
- A game that is not from Steam and that you removed and added again keeps its backups, if it is in the same folder.
- They are on the same computer as your saves. Furokuya copies them nowhere else, so they don't help when the drive breaks.

### Going back

- "Restore" says first what is there now and what will be there afterwards. Then the saves are exactly those of the backup: saves that are not in it leave the game. All that was there is backed up before, so you can come back to it with the newest backup of the list.
- Furokuya checks the whole backup and copies it beside your saves before it changes the first one. It replaces or deletes a save only while the same file is in one of the two backups. When anything fails, it puts back what was there. When the computer goes off halfway, the restore is finished when you open "Saves" again or at Furokuya's next start, unless you played since.
- The game has to be closed, and Furokuya waits some seconds until Proton is gone too.
- Steam Cloud can have other saves than the ones you went back to. Steam may then ask which to keep when you start the game: choose the files on this computer.

### Where the saves are

There is no rule for where a visual novel keeps its saves, so Furokuya looks in these places:

- in the game's own folder, going by the names of folders and files ([the same ones](#good-to-know) a patch leaves alone),
- in the Windows user's folders and `ProgramData` of the game's Proton folder. That belongs to one game, so what programs like Windows, Proton or Unity's reports don't put there is the game's,
- in Steam's list of the files it keeps in its cloud for the game,
- for games made for Linux, in the folders of Ren'Py, Unity and Godot in your home folder and in folders with the game's name.

When one place is clear, Furokuya uses it without a question. Ren'Py writes every save into two folders, and both are backed up and restored together. When several are possible, or none is clearly the one, "Saves" asks once. "All of these" is the safest choice when you are not sure. "Save folder" shows the folder in use and changes it. The backups you have stay, and each goes back to where it came from, also after the game was moved or starts with another .exe.

- You can choose any folder that has only saves in it. Furokuya refuses one with programs, with Windows itself, with other games or with your own things, because a restore takes out what is not in the backup.
- In the game's own folder itself, only the files that are named like saves count. Everything else there is left alone.
- Some games made with Unity keep their progress in the Windows registry. Furokuya does not back that up.
- A game made for Linux that is not from Steam is only backed up after playing while Furokuya is open: nothing tells later that it was played.

## Covers and descriptions

- Matches Steam App IDs against VNDB (Visual Novel Database) metadata.
- Automatically downloads and caches high-quality cover art and game information locally.
- Steam grid art is written only to the active Steam account (the most recently logged-in one). When Steam does not say which one that is, nothing is written and the artwork browser says so. Automatic art fills empty slots only. Art you pick yourself replaces the existing grid file in place, with no backup: the new file is written to a temporary file in the same folder and renamed over the old one. With [the connection to the running Steam](#changing-steam-while-it-runs), Steam shows a cover, banner or logo you pick at once; otherwise, and for icons, after its next start. Old `grid-backups` folders from earlier versions are left on disk for you to delete.
- The settings "Adult pictures" and "Animated pictures" count for automatic downloads as well, from the moment they are changed. With adult art off, SteamGridDB is asked for safe pictures only, and VNDB covers rated above 1.3 of 2 for sexual content are left out; a cover without a rating is shown. Pictures Furokuya already has stay.
- Art that is found by name belongs to a game of exactly that title. Capitals, punctuation, full-width letters and the name of an edition do not matter. Without such a title there is no automatic picture.

## Games that are not from Steam

- The installer adds Furokuya itself as a non-Steam game, with portrait, wide capsule, hero, and icon art. Installing again fills art slots that are empty and replaces Furokuya's own older pictures. Art you picked for it stays.
- The app can also register a visual novel in Steam's `shortcuts.vdf`. The update is written to a temporary file and moved into place with `os.replace`. Steam rewrites `shortcuts.vdf` when it exits, so Furokuya writes it only while Steam is closed.
- Steam names a game's Proton prefix (with its saves), art and settings after the id stored in the shortcut. Furokuya uses that id and keeps it when it updates or replaces a shortcut, also under a new title.
- A shortcut is recognised by the path of its executable. If a different one has the same name or id, Furokuya shows it and asks before it replaces it, and it replaces only the one it showed.
- "Add a game" asks for the game's folder first. The page after it shows the title, what VNDB knows about it, the cover and the file that starts the game, and each of them can be changed before the shortcut is made. When several files could start the game, Furokuya asks which one. A title from the catalogue is filled in only when the folder's name clearly fits one visual novel.
- "Saved folders" in the choice of the game's folder has the folders you saved there, to be quick at the places where your games are. Open a folder and press "Save this folder" (Y on the pad, F4 on the keyboard), and the same again to take it out; Y also does that in the list. As long as you have none, Furokuya shows up to five folders there that look like games. Saved folders are only a shortcut: they are not searched as a whole like the "Game folders" in Settings.
- After "Search VNDB", and with "Choose a title" on the same page, you pick the title from the names VNDB has for the novel, or type your own. The name you searched for goes first, then the setting "Titles for games you add". For a novel that Furokuya recognized by itself, it asks VNDB for the names by its id. A title you picked or typed is never replaced.
- "Change title" on the page of such a game gives its shortcut in Steam another title. The shortcut keeps its id, and with it its Proton prefix and art. Furokuya then also remembers which visual novel the game is, since it may have been found by the old title.
- "The .exe it starts with" in "Advanced settings" (behind "Doesn't run right?" on the page of the game) is the file Steam starts. "Change" picks another one when the first was wrong. The shortcut keeps its id, so its artwork, Proton version, launch options and Proton prefix stay, with the saves in it. The game then starts in the folder of the new file. An icon that came from the old file is replaced by the one of the new file; one you chose stays. Furokuya refuses a file that another game in Steam starts with.
- Furokuya looks for a game's patch and its backup in the folder of the file that starts it. When the game is patched or has a backup and the new file is in another folder, it asks first. Changing back brings both into view again.
- For a game from Steam the same row only shows the file, from Steam's own list. When that has several for the game, all are named.
- Some shops sell the full version of a novel whose Steam version needs a patch. Furokuya cannot tell the two apart, so you say it: tick "This version doesn't require a patch" when you add the game (behind "Change" when Furokuya found it in your folders), or press "Mark as patched" at the top right of its page later. The game then counts as patched, "Get the patch", "Apply patch" and questions about patches for it go away, and nothing changes in its files. "Mark as not patched" in the same place takes it back. The mark is saved with the settings, under the id of the shortcut, and is forgotten when the game is removed from Steam; for a game that you ticked while adding it, Furokuya remembers the tick for its folder. Games from Steam have no such mark.
- "Hide in Steam", at the top right of a game's page beside "Hide from library", keeps the game out of the library in Steam, whether it is from Steam or not. "Show in Steam" in the same place takes it back. For a game you add yourself you can also tick it while adding (behind "Change" when Furokuya found it in your folders). When several games share a cover, it hides only the one whose page is open. It is the same as hiding the game in Steam yourself: Steam lists it under its hidden games, and what you change there shows on the page of the game in Furokuya. It works only with [the Steam debugger](#changing-steam-while-it-runs), because Steam ignores the mark for it in its files. When Steam is closed or does not answer, the wish is saved and Furokuya tells Steam when both are open. The game stays in Furokuya's library; "Hide from library" is for that one. Hiding is not privacy: whether friends see what you play is a separate setting in Steam.
- With "Game folders" in Settings, "Add a game" first shows what Furokuya finds in your folders and Steam does not have yet; "Another game" there leads to the choice of a folder or file as before. Furokuya only reads these folders, down to four levels, for at most 90 seconds, and shows at most 200 games at a time. Visual novels it knows are ticked beforehand. Others are listed without a tick, because Furokuya cannot tell whether they are visual novels, and so are games that several files could start.
- For the names it does not know, up to 60 in one search, Furokuya asks VNDB, and takes an answer only when a title or alias is exactly the name of the folder. So VNDB gets the names of those folders, and of the known ones the ids for their covers.
- "Change" beside a game corrects its title, visual novel or starting file, or marks it as "Not a game". Furokuya saves that with its settings, under the path of the folder. Settings can show the marked ones again.
- When Steam runs and does not take a game itself, the ticked games wait together: in Game Mode in the queue, on the desktop for one question whether to exit Steam. A game whose title another shortcut has already is left out and stays on the page with the reason.
- That catalogue has only visual novels with a Steam release. When it does not have the title, the page sends the title to VNDB by itself, also after you changed it. A novel is filled in when it alone has exactly this title or alias, whatever the punctuation and capitals. Otherwise the page shows the closest one, which counts only after you press "Yes, this one". Without an answer from VNDB the game can be added all the same. "Search VNDB" finds any other one, by its name in any language or an alias, by its number (`v97`) or by the address of its page. Furokuya sends VNDB only what is in the search field. The choice is saved with the settings, under the id of the shortcut: it decides the cover, the rating and the details, whatever title the game has in Steam, and is forgotten when the game is removed. Your own title stays when you typed one. To choose another novel later, press "Change novel" at the top right of the game's page ("Find on VNDB" when Furokuya does not know the game); Steam does not have to be closed for that, and art that the game already has stays.
- When a game you added has a title that neither the catalogue nor a choice of yours explains, a scan asks VNDB for it, at most 15 titles at a time. Only an exact title or alias that a single visual novel has counts ("and" and "&" are the same), and nothing is guessed. Furokuya sends only the title, keeps the answer in its cache, and asks again after 7 days, or after a day when nothing was found. Other programs you have in Steam are never sent.
- The icon of a game you add comes from the program that starts it, or else from its cover. Another one can be chosen with "Icon" on the artwork page. Steam finds it by a path in its list of games: when the running Steam cannot be told, that waits until Steam is closed, and the page says so. An icon you set in Steam from another folder stays when you add the game again. Games from Steam keep Steam's own icon, so the artwork page has no "Icon" for them.
- Adding a game that Steam has already changes that shortcut: a new title, the visual novel, a missing icon and empty art slots. Launch options and play time stay. Only a new title needs the Steam debugger, or a closed Steam. Letting another game's shortcut start this game needs a closed Steam in any case.
- When Steam has to be closed for a change, the question says why, and so does the log.
- Removing a shortcut deletes its Steam art in every format. Adding the game again puts back the art Furokuya has in its cache.
- Shortcuts and their art (Furokuya's own and the ones added from the app) go only to the active Steam account's profile, never to every profile under the Steam folder. Removing a shortcut also changes only that profile. If several profiles exist and Steam has not recorded which one logged in last, nothing is written and Furokuya asks you to log in to Steam with the account you play on and try again.

## Changes to Steam

- A game that Steam does not have yet can be added while Steam runs, in Game Mode too: Furokuya hands Steam the game's file through Steam's own "Add to Steam" link, and Steam makes the shortcut. That link takes no title. With [the connection to the running Steam](#changing-steam-while-it-runs), Furokuya sets the title and the pictures at once. Without it, Steam calls the game after its file ("Game.exe") until Steam has been closed once, and shows the pictures after its next start; the library shows your title right away.
- With that connection, another title or .exe for a game and removing one work at once too. Steam still has to be closed for everything else, such as replacing a shortcut or a launch option, for adding a game to the Flatpak version of Steam, and for a game that Steam did not take.
- When a game is removed while Steam runs, Furokuya has Steam remove the shortcut, and deletes its art once it is gone from Steam's file. Without the connection, or when another shortcut has the same id, the removal waits until Steam is closed, as before.
- A change queued while Steam runs (Game Mode) is applied once Steam is closed: by the daemon or an open window, which both look every two seconds. So restart Steam to apply it: close it, wait a few seconds, and start it again. On SteamOS do that from Desktop Mode, because Game Mode starts Steam again at once. Furokuya does not have to be open for it, unless its daemon does not run. An open window notices within half a minute what the daemon applied. It waits for the Steam account that was in use when you made it, except for switching LunaTranslator off or removing it, which covers every account.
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

### Changing Steam while it runs

The first time you add, rename, hide or remove a game, choose artwork, or change a game's Proton version or launch options, while Steam runs, Furokuya asks whether it may change Steam directly. You can also turn that on or off in Settings > Steam.

- **On:** new titles, new artwork, hidden and removed games, another Proton version and the "Japanese language and time" switch are in Steam right away. An icon is there right away too, when the game is new in Steam or had an icon before. A game that never had one shows its first icon after Steam's next start. Steam has to be restarted once before this works, and once more after you turn it off.
- **Off:** you have to restart Steam to apply such changes, on SteamOS from Desktop Mode, as described above. Hiding a game in Steam does not work at all.

What it does: Steam has a debugging connection, which it opens when the empty file `.cef-enable-remote-debugging` is in its folder. Furokuya makes that file, as the installer of Decky does. Steam listens only on the device itself (port 8080 at `127.0.0.1`, or at `::1` when another program has that one), so other devices on your network cannot use it. Decky has a setting of its own that opens it to the network; Furokuya does not touch that.

What the risk is: the connection has no password. While it is on, any program on the device can use Steam as you, as long as you are signed in. It could read what Steam shows, change settings, or set a launch option that runs a command. It could probably also buy something with your Steam Wallet or a saved payment method. We have not tried that, but do not count on Steam asking you first.

- A harmful program has to be on your device already, and most programs that run as you can change Steam's files without this too. The connection matters most for programs that otherwise cannot reach Steam: sandboxed apps, such as Flatpaks with network access, and other users of the same computer.
- Turn it on only if you trust what you have installed. If you are not sure, leave it off: everything but hiding games in Steam still works, but Steam has to be restarted for changes.

- When Decky or something else has turned it on, Furokuya uses it without asking, and never turns it off.
- The uninstaller removes the file only when Furokuya made it and Decky is not installed.
- Another program may use port 8080 at one of the two addresses. When programs hold it at both, Steam cannot open the connection. Settings then says that Steam does not answer, and changes wait until Steam is closed.

## The window and the Steam Deck

- A dark window drawn with Qt Quick on the graphics card, which works as well with a gamepad as with a mouse, a keyboard or a finger. Without a working graphics card the processor draws it, which is slower.
- `furokuya --tk` opens the old window, as it was up to 0.5.0. It is no longer supported. Both use the same settings. Open one at a time.
- The library shows what can be patched now first. The selected game fills the top of the window with its picture, its status and the button for the next step. X does the same as that button. A press on the cover opens the game's page, where you also find "Re-apply" for a patched game.
- "Play" on a game's page, or in the library when there is nothing to patch, starts it through Steam, as Steam's own button does, so Proton, launch options, cloud saves and play time work as always. Steam is started first when it is closed. Games that are not installed have no Play button. While Furokuya patches or restores a game, scans after that or waits for Steam to exit, it starts no game.
- While a game runs, "Stop" stands in place of "Play", wherever you started the game. Furokuya looks every two seconds, and every five while you are in another window. It recognises a game by the number that Steam gives to everything it starts, so a game counts as running until its last program has ended, also when a small launcher opened it and closed. Steam itself can say then that the game is not running any more.
- "Stop" asks first: the game ends at once, and what you have not saved in it is lost. Its programs are asked to end, and after five seconds they are made to. Proton, Steam and LunaTranslator then finish as when you close the game yourself.
- Below the developer and the length, the page of a game says which engine the game is made with and which Proton it runs with. "Set by you" is a version you chose for this game in Steam. Without one it is the Proton the game ran with last, so a game that was never started shows none. The engine is the one VNDB names for the Steam release, else the one the game's files show, else the one all Windows releases share. For a game that is not from Steam the files come first. What Furokuya does not know is left out.
- "Doesn't run right?" on the same page looks for a fix, see [below](#when-a-game-doesnt-run-right). "Advanced settings" is behind that button, with the .exe the game starts with, the Proton version, the Japanese language, the older graphics mode, Microsoft's video files, an [error log](#an-error-log-to-share), and the launch options Steam has for the game. Furokuya shows those as they are, with its own part in pink. "Explain" says what each part does, and has a button that copies the line. To change your own part, open the game's Properties in Steam.
- "Proton version" there lists the Proton versions that are installed, the newest first, and "Steam's choice". It changes Steam's own setting for the game, the one under Properties > Compatibility, and counts from the next start. "Undo" brings back what was set before Furokuya's first change. A version you chose in Steam after that is yours, so Furokuya does not undo it.
- The page says first when a change counts. While Steam is closed it is made at once. While Steam runs, Furokuya asks Steam to make it when [the Steam debugger](#changing-steam-while-it-runs) is on. Else it offers to exit Steam on the desktop, and in Game Mode the change waits until Steam is closed. To give up a change that waits, choose the version that is set now.
- Furokuya does not download Proton versions. ProtonPlus does, for example GE-Proton. A game made for Linux that gets a Proton version runs as its Windows version, which Steam then downloads.
- "Japanese language and time" there starts a game as on a Japanese computer: Proton gets `HOST_LC_ALL=ja_JP.UTF-8` and `TZ=Asia/Tokyo`. It helps with garbled text and with games that refuse to run elsewhere. It does not translate anything, and does nothing for a game that runs without Proton.
  - Furokuya puts a starter of its own, `~/.local/share/furokuya/bin/furokuya-launch`, in front of `%command%` in the game's launch options and leaves the rest as it is. The settings are in `~/.local/share/furokuya/launch/`, one file per game. The starter reads them and then starts the game, also when they are missing or damaged.
  - The first time needs Steam, in the same way as the Proton version. After that a change counts from the next start of the game, also while Steam runs. Turning it off works at once too. The starter then leaves the launch options, when Steam runs perhaps only after it closes.
  - When your own launch options set a Japanese language already (`HOST_LC_ALL`, `LC_ALL` or `LANG`), the page says "Set by you" and Furokuya leaves it alone.
  - It is not possible with the Flatpak version of Steam, which cannot see Furokuya's folder.
- "Older graphics mode" uses the same starter and gives Proton `PROTON_USE_WINED3D=1`: the game is drawn with WineD3D and OpenGL instead of DXVK and Vulkan. It helps against DirectX errors at the start, flicker and crashes in some games. Most games get slower with it, some much slower, but a few slow ones only run well like this, above all games made with ExHibit.
- The bottom bar shows the keys, the buttons of an Xbox pad or Steam Deck, or the signs of a DualSense, whichever was used last. In Game Mode it always shows those of the pad.
- Seamless operation in Steam Deck Desktop Mode, or launched via Game Mode as a non-Steam shortcut.

### Limits

- Closing the window while a job runs asks first: "Keep open" or "Close when finished". The window then closes by itself, unless the job failed or Furokuya has a question or a note for you. There is no button that cuts a job off. SIGTERM, SIGINT (Ctrl-C) and SIGHUP also wait for the job. While Furokuya waits, a second SIGTERM or SIGINT ends it at once, if it comes at least a second after the first: a logout sends several signals together. SIGHUP never ends it at once.
- Settings > Backups has "Ask every time", "No backup", "Light backup" and "Full backup", separately for Steam games and for other games.
- Every change in Settings is saved at once. The SteamGridDB key is saved when its field is left, also by closing the window. When a change cannot be saved, the window stays open and says so; the change counts until Furokuya closes.
- "Play" and "Launch with LunaTranslator" do not count as a job: the window can be closed while the game runs.
- Closing the window while a change waits for Steam to exit names that change. Closing then drops it.
- A question on the game page ("Re-apply patch", "Restore backup" and so on) covers the whole window until you answer it. "Remove from Steam?" and "Which game is this patch for?" are asked on the page itself.
- The file picker shows at most 400 folders and 400 files of a folder, and only the newest 120 pictures. It has no type-to-filter (see the [roadmap](DEVELOPMENT.md#roadmap)). "Saved folders" is there when you add a game; the pickers for patches and pictures do not have it. Its suggestions come from your home folder and the drives, three folders deep at most, and never from a network share.
- The name of a network share has to be typed: the SMB library Furokuya uses cannot ask a server for its shares.
- The Luna launch is blocked while Furokuya waits for Steam. With a link overlay open, the Luna project link and Get key are not reachable from the pad; B or A closes the overlay first.
- The Game Mode link QR uses a fixed mask (valid, no penalty scoring) and holds links up to about 270 bytes. The overlay still shows the address if a link is too long.
- The artwork browser gives Steam one picture at a time. Of several picks for the same slot the last one counts. Picks that wait are still applied after the browser is closed, but not after Furokuya is closed.
- The game page shows developer, release date, length and synopsis from VNDB. Furokuya asks for them when you open the page, or when you add a game whose title VNDB knows, sends only the VNDB id, and keeps the answer for 7 days (without internet, longer). It also asks which engine the releases of the novel use. Spoilers in the synopsis are left out, and so is a line VNDB knows nothing about.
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
- Pictures are read and drawn beside the window, so it keeps moving meanwhile. What the window still waits for itself is short: finding Steam and checking whether it runs, when it starts and before a change of Steam's files, and looking for protontricks in the settings of LunaTranslator. The localconfig read cache keeps one entry per file for the session. The search starts 60 ms after the last letter.
- When every source says that it has no hero or no portrait cover for a game, Furokuya does not look again for 7 days. A new SteamGridDB key, a changed art setting or new Steam art is picked up only then, or when the marker (`*.hero-miss`, `*.header-only` in `~/.cache/furokuya/covers`) is deleted. A source that could not be reached or refused the key leaves no marker. A server that fails twice in a row is left alone for two minutes or until the next scan. The game page's own Steam hero search still runs.
- The Luna result file is plain on disk by design, readable only by its owner.

## When a game doesn't run right

Press "Doesn't run right?" on the page of the game and pick what you see. Furokuya suggests one fix and says why. When you agree, it makes the change. Play up to the place where it went wrong, come back and say whether it helped:

- **Yes:** the fix stays on for this game.
- **Partly:** it stays on, and Furokuya looks for another one to go with it. A game can need several together.
- **No:** the game goes back to how it was before this fix, and the next one comes.

You can leave the page while you play. It then has a line that asks whether the fix helped.

| What you see | What Furokuya tries, in this order |
|---|---|
| Videos are black, silent or skipped | GE-Proton 11, GE-Proton 10, [Microsoft's video files](#microsofts-video-files). Games of three engines get [an order of their own](#videos-by-engine) |
| Text is garbled or missing | Japanese language and time |
| It doesn't start | Japanese language and time (a box that says "Syntax error" is a sign for it), unless VNDB says the novel was not written in Japanese; the older graphics mode; GE-Proton 11. ISM games get the older graphics mode first |
| The picture flickers or is broken | The older graphics mode, then GE-Proton 11 |
| It crashes or freezes | The older graphics mode, Japanese language and time, GE-Proton 11. FVP games get the language first, and ISM games get Microsoft's video files after the older graphics mode |
| It is slow | The older graphics mode off, when Furokuya had turned it on; GE-Proton 11; Valve's own Proton; the older graphics mode on. ExHibit and Flash Player games get that mode before the Proton versions |

- The order comes from player reports on [ProtonDB](https://www.protondb.com) up to November 2026, matched with the engines on VNDB, and for slow games and ISM also from our own tests. It says what is likely, not what is sure to work.
- What is on already is not suggested, also when you set it yourself, and neither is a Proton version that would take back a fix that helped. "Skip" leaves out what you tried before.
- Furokuya does not download Proton versions. When the likeliest one is missing, it leads you to ProtonPlus, which installs it.
- When nothing is left to try, "ProtonDB" opens what other players wrote about the game, "Save error log" makes [a file](#an-error-log-to-share) for someone who may know more, and "Start over" tries everything again.
- "Undo all fixes" lists what each setting goes back to, and then takes back everything Furokuya changed about how the game starts. Your saves, the patch and what you set yourself stay.
- What was tried is in `~/.local/share/furokuya/fixes.json`. Nothing of it is sent anywhere.

### Videos, by engine

| Engine | What Furokuya tries for videos, in this order | Why |
|---|---|---|
| KiriKiri | GE-Proton 11, then Microsoft's video files | With GE-Proton 10 alone, most of these games crash at a video, so it is left out |
| CatSystem2 | GE-Proton 10, then it tells you how to turn the videos off in the game | GE-Proton 11 plays the sound to a black picture |
| ISM | Microsoft's video files, then GE-Proton 11 | It worked with Proton 9.0, these files and the older graphics mode. That is from one game only |

- When Microsoft's video files are next and the game runs with GE-Proton 11, Furokuya asks you to choose another version first, because the two don't go together.
- [video-fixes.csv](video-fixes.csv) has what the reports say, counted for each engine. It has [a license of its own](#licenses).

## An error log to share

When you ask someone for help with a game, "Save error log" gives you a file for them. It is in "Advanced settings", and in "Doesn't run right?" when no fix is left. Furokuya sends nothing: the file is saved in your downloads, and you decide who gets it.

- **What is in it:** the game's title, engine and patch, how the game is set and what you tried, your system, graphics card, processor and Proton version, and Proton's own log. Of a long log the first 1 MB and the last 4 MB are kept.
- **Proton's log** has to be recorded first, because Proton writes one only when it is asked to. Press "Record a log", play until it goes wrong, close the game and come back. Proton writes the log until the game has ended, so the page waits for that before it offers the whole log. When a game can't be closed, "Save it so far" saves what there is, and the log goes on. Furokuya turns the log on for that one start (`PROTON_LOG=1`), with the same starter in the launch options as the Japanese language. The game can be slower that time. "Save without it" makes the file without a log.
- **What is taken out:** your user name and your full name, the name of the computer, the names and numbers of your Steam accounts, email addresses, and the way to your folders. Of a path only the part inside the game, its Proton folder or Proton itself stays. The file says "removed" in those places.
- A name of up to three letters is only found as a whole word, and names that say nothing about you, such as "deck", stay. A log can also hold things that nobody expects. So press "Read it first", which shows the whole file, before you share it.
- A log you turned on yourself with `PROTON_LOG=1` in the launch options is used too, when it is newer. Furokuya does not delete that one. Its own, in `~/.local/share/furokuya/logs/`, is deleted once the file is saved.
- With the Flatpak version of Steam no log can be recorded, so the file comes without one.

## Microsoft's video files

Some games play their videos only with Microsoft's own files, whatever Proton version they run with. "Doesn't run right?" offers them when the Proton versions that are [likelier for the engine](#videos-by-engine) did not help, and "Advanced settings" has them too.

- [Protontricks](https://github.com/Matoking/protontricks) installs them: it runs `protontricks <app id> -q --force wmp9`, which downloads Windows Media Player 9 from the internet and installs it in the Proton folder of this game. Furokuya comes with none of these files. Protontricks has to be installed, on SteamOS from the Discover app. Its Flatpak version gets access to the Steam library of the game for that one run.
- The game has to have been started once, and has to be closed. The files are for 32-bit games, so they are not offered when the program of the game is 64-bit.
- They cannot be installed while the game runs with GE-Proton 11, also under another name such as "Proton-GE Latest". It has a video system of its own, and Microsoft's files can get in its way: a KiriKiri game whose opening video worked with it stopped there with an error once they were installed. If a video still does not play, choose another version first, such as Proton 9.0. While the files are installed, GE-Proton 11 is not suggested either.
- Furokuya first copies the game's whole Proton folder, which can take a few hundred megabytes or more. It checks the space before. The copy is in `furokuya-video-files`, beside the folder itself in `steamapps/compatdata/<app id>`.
- Afterwards Furokuya looks whether Microsoft's files are there, because the installer can report a failure although they are. If they are not, the folder goes back to how it was.
- **Undo** brings the copy back. Everything on the game's drive C that was written since the files were installed comes along, apart from the folders `windows` and `temp`. Settings that a game keeps in the Windows registry go back to how they were before.
- The folder from before the undo is kept, in case a save is missing. "Microsoft's video files" in "Advanced settings" then offers to bring it back or to delete it. Before you bring it back, choose another version than GE-Proton 11.
- It takes back nothing the user installed with Protontricks or winetricks.

## Video overrides

- `fix_codecs` of the background service sets which video files Proton prefers. The window no longer offers this: going by Wine's code, it changes nothing without Microsoft's files. The prefix in the Steam library that holds the game is used first; the message says so when only another library has one. The first run keeps a copy of the registry as `user.reg.furokuya_bak` in the prefix.

## LunaTranslator

- Settings can download the official x64 [LunaTranslator](https://github.com/HIllya51/LunaTranslator) release (GPLv3) on request, verify its size and sha256 digest, and store it under `~/.local/share/furokuya/lunatranslator/`. It is not bundled, not a Furokuya dependency, and is not downloaded until you ask.
- A game page button starts the game and schedules LunaTranslator in that Proton prefix through `~/.local/share/furokuya/bin/luna-launch`. The button stays disabled until LunaTranslator is installed, protontricks is found, and a Proton prefix exists. Furokuya looks for `protontricks-launch` on `PATH` and in `~/.local/bin`, then for the protontricks Flatpak, and last where it found it before. It does not install protontricks. If the game then runs without LunaTranslator, the window says why.
- A separate per-game toggle can write a Steam launch option after a confirm dialog. Furokuya copies the Steam config it is about to edit, keeps other launch-option text, and never adds a game to the library. The option is added only in the active Steam account's profile. It is refused on the Flatpak version of Steam, which cannot see Furokuya's folder; switching it off still works there.
- An update keeps LunaTranslator's settings and history: its `userconfig` and `cache` folders, with the translation history, downloaded models and dictionaries, and logins (`cache/temp` and `cache/update*` are cleared). Removing it asks whether to keep or delete them; "Delete settings" deletes the history too. Settings you kept can be deleted later with the same button in Settings. Removal always clears Furokuya's wrapper from the launch options of every Steam profile. The wrapper file itself stays as a small stub that only starts the game, for a launch option that still names it.
- An update or removal that was interrupted loses nothing: the next one brings the settings back first. When there are two versions of a file, the one in use stays and the other is kept in `~/.local/share/furokuya/lunatranslator-settings.furokuya-found`, and Furokuya says so. Furokuya does not update or remove a `lunatranslator` folder that you replaced with a link.

## Licenses

Furokuya is free software, copyright (C) 2026 xjmac, under the
[GNU General Public License, version 3](../LICENSE) (GPL-3.0-only). You may use, change and share it.
If you pass on a copy, changed or not, it stays under the same license, and whoever gets it must be
able to get its source code too. It comes without any warranty. The license has the exact terms.

Versions up to and including 0.4.1 were released under the MIT License and stay under it.

These parts have licenses of their own:

The window's font, Zen Kaku Gothic New, is under the
[SIL Open Font License 1.1](../furokuya/gui/fonts/OFL.txt). The old window (`furokuya --tk`) copies it
to `~/.fonts`, and the uninstaller removes it from there. What Furoko says on the covers is drawn with parts of
Mochiy Pop One and Zen Maru Gothic, under the
[same license](../furokuya/gui/pictures/furoko/OFL.txt).

The window is made with [Qt](https://www.qt.io) and Qt for Python (PySide6), copyright (C) The Qt Company Ltd. and
other contributors, under the
[GNU Lesser General Public License, version 3](https://www.gnu.org/licenses/lgpl-3.0.html). The installer downloads them
unchanged from PyPI as the packages `PySide6_Essentials` and `shiboken6`, and you may put another version in their place
in `~/.local/share/furokuya/venv`. Their source code is at [code.qt.io](https://code.qt.io/cgit/pyside/pyside-setup.git/).

`innoextract` is a separate program by Daniel Scharrer that Furokuya downloads when a patch needs it.
Its license is put beside it. [More about innoextract](INNOEXTRACT.md).

The list of visual novels, both `vndb_steam_database.json` and the newer one Furokuya downloads, is not under the
GPL. It holds data from
[VNDB](https://vndb.org), made available under the
[Open Database License 1.0](https://opendatacommons.org/licenses/odbl/1.0/). Any rights in its individual
contents are under the [Database Contents License 1.0](https://opendatacommons.org/licenses/dbcl/1.0/).
[VNDB's own page](https://vndb.org/d17#4) says so. This notice is installed with Furokuya, as
[VNDB-LICENSE.md](../furokuya/VNDB-LICENSE.md).

[video-fixes.csv](video-fixes.csv), from which the order of the fixes for videos was made, is not under the GPL either.
It contains information from [ProtonDB](https://www.protondb.com) ([its data](https://github.com/bdefore/protondb-data),
the export of November 1, 2026) and from [VNDB](https://vndb.org), which both make it available under the
[Open Database License 1.0](https://opendatacommons.org/licenses/odbl/1.0/). The file is under that license too, and any
rights in its individual contents are under the
[Database Contents License 1.0](https://opendatacommons.org/licenses/dbcl/1.0/). Furokuya is not part of ProtonDB or VNDB.

Optional LunaTranslator support downloads the official binaries from
[HIllya51/LunaTranslator](https://github.com/HIllya51/LunaTranslator), which is GPLv3.
Furokuya does not vendor that project. The copy under `~/.local/share/furokuya/lunatranslator/`
is separate from Furokuya and keeps its own license.
