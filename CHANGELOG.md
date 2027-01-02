# Changelog

## 0.6.1 (2027-01-02)

- The old window (`furokuya --tk`) is still there, but it is no longer supported.
- On a desktop that is scaled, for example to 125%, many pictures were drawn too small and then stretched: the loading screen with the name "Furokuya", the first page, the page of an empty list, the large picture above the library, the covers, the picture behind a question and the QR codes. Now they are as sharp as the screen, also after the window moves to another one. At 100%, as on the screen of a Steam Deck, they look as before.
- The loading screen has a larger picture for windows beyond 1920 x 1200.
- Furokuya backs up your saves. After you close a game it copies them if they changed, and keeps the newest 10 copies. What you played while Furokuya was closed is backed up at its next start. "Saves" on the page of a game shows the backups, makes one at any time and goes back to an earlier one. Your saves of now are always backed up before that. Furokuya finds the saves in the game's own folder, its Proton folder, Steam Cloud's folder or your home folder, and asks once when it isn't sure. Nothing is copied to another computer.
- "Play" turns into "Stop" while a game runs, on its page and in the library. "Stop" ends the game after a question, because what you have not saved in it is lost. It does not matter where the game was started, and Furokuya also sees a game whose launcher has closed.
- "Save error log" records until the game has ended. Before, it offered the log as soon as the game had started, and saving it then kept only the start and deleted the rest. While the game runs, "Save it so far" saves what there is and leaves the log alone.
- "Doesn't run right?" also tries the older graphics mode for slow games. ExHibit and Flash Player games get it first, all others last, because it makes most games slower.
- "Doesn't run right?" has a better order for videos, counted from 434 player reports on ProtonDB. KiriKiri games get GE-Proton 11 and then Microsoft's video files, without GE-Proton 10 in between, which mostly crashes them. CatSystem2 games get GE-Proton 10 only, and then Furokuya tells you how to turn the videos off in the game. ISM games get Microsoft's video files first, and the older graphics mode when they don't start.
- When a game runs with GE-Proton 11 and only Microsoft's video files are left to try, Furokuya leads you to the choice of another Proton version instead of ending there.
- Settings > Advanced and the guide credit ProtonDB, whose data is under the Open Database License.
- "Advanced settings" shows the .exe a game starts with. When you picked the wrong one for a game that is not from Steam, "Change" there picks another, and you don't have to remove the game and add it again: its artwork, Proton version, launch options and saves stay. With the Steam debugger on, Steam takes it while it runs. Otherwise Steam has to be closed for it, as for a new title. For games from Steam, Steam chooses the file.
- "Hide in Steam" works for games from Steam too, not only for those you added yourself. The button is now at the top of a game's page, beside "Hide from library".
- On the page of a novel with several games, the buttons for its games no longer cover the ones at the top when the window is small.
- The parts of Furokuya that were only there for a plugin for the Quick Access menu are gone: `furokuya --daemon` no longer listens on a socket, and it cannot patch or restore games any more. The plugin was never published, and everything it did is in the window. The background service `furokuya.service` stays and now does one thing: it applies changes that wait for Steam to be closed, so the window does not have to stay open.
- `fix_codecs`, what was left of "Fix video", is gone with them. "Microsoft's video files" in "Advanced settings" does the real thing.

## 0.6.0 (2027-01-01)

- Furokuya has a new window, made with Qt Quick instead of Tk. It looks and works as before, and it is much smoother: the graphics card draws it, lists and pages glide instead of jumping, and it hardly ever stands still while it reads covers or looks for games. With 1,000 games the library was complete three times as fast in our measurement. It takes a little longer until the window appears.
- `furokuya --tk` opens the old window, for the case that something does not work in the new one yet. It will go in a later version.
- The mouse wheel gets faster when you keep turning it, for a long library.
- The installation is about 250 MB larger and the first download about 100 MB, because Qt comes with it. An update only downloads it again when Furokuya needs a newer version.
- Furokuya needs a Linux with glibc 2.34 or newer now, such as a current SteamOS, Ubuntu 22.04 or Debian 12. The installer and the window say which part of the system is missing, and the installer changes nothing then.
- Patches that come as a .7z made on Windows can be applied. Furokuya took the folders in such an archive for files that were missing, and stopped with "7z did not unpack every file". A file that is really missing still stops the patch.
- Many patches are packed as one folder whose contents belong into the game. Furokuya copied that folder itself into the game, said that the patch was applied, and the game did not change. Now it leaves the folder out when what is in it fits the game, and tells you when a patch may be in the wrong place. For a game that was patched this way, press "Re-apply patch": the files move to the right place and the extra folder goes.
- The list of visual novels now comes from Furokuya's repository on GitHub, which makes it anew once a day from VNDB's public API. Before, every Furokuya asked a VNDB page that is meant for people only. A game that is new on VNDB can take a day or two to appear. Settings > Advanced credits VNDB, and the notice about its data is installed with Furokuya.

## 0.5.0 (2026-12-30)

- Games that are not from Steam can be hidden in your Steam library. Tick "Hide in Steam" when you add the game, or press the button of that name on its page later. "Show in Steam" brings it back. Steam keeps such games in its own list of hidden games. Furokuya needs the Steam debugger for this and offers to turn it on. When Steam is closed, the change waits until Steam and Furokuya are both open.
- Resizing the window is much smoother, above all on the page of a game. Its text disappeared at every step, and the whole page went blank for a second when the texts changed size. Furokuya searched all installed fonts again each time it wrote something, which is slow on a desktop with many fonts. Now it keeps the ones it uses, so other pages open faster there too.
- Looking for games in your folders no longer ends Furokuya with "BadAlloc" when it finds many. The background of a long list was painted in one piece as high as the whole list, which some graphics drivers cannot do. Now it is as high as the window, in every list with the lake behind it.
- While it looks, the strip at the top counts the games without flickering, and the list is only added to. It is also much faster with many games.
- "Save" and "Not a game" after "Change" in that list lead back to it at once. With many games, the window was almost empty for some seconds before.
- Games that are not from Steam can be marked as needing no patch, for example the full version of a novel from another shop. Tick "This version doesn't require a patch" when you add the game, or press "Mark as patched" at the top of its page later. The game then counts as patched, and Furokuya no longer asks for a patch. "Mark as not patched" takes it back.
- The box of a game without a tick can be seen again in the list of games that are not in Steam yet.
- "Which game do you want to add?" starts with your own saved folders instead of suggestions. Open any folder and press "Save this folder" (Y, or F4), for example one that has a folder for each game. The same button takes it out again. Until you save one, Furokuya still shows folders that look like games there.
- The list of places beside it is shorter. The subvolumes of a BTRFS drive are no longer listed as drives of their own, and the games of a Steam library only when no other place leads to them.
- The page that adds a game asks VNDB by itself when the list that Furokuya keeps does not have the title, for example because the novel is not on Steam. Before, it said that it did not know the title until you pressed "Search VNDB". When exactly one novel has this name, whatever the punctuation and capitals, it is filled in. Otherwise the page shows the closest one, and you say whether it is the right one.
- "Save error log" makes a file you can give to someone who may know what is wrong with a game: how it is set, what you tried, your system, and Proton's own log, which Furokuya records for one start of the game when you ask for it. Your names, your folders and your Steam account are taken out, you can read it first, and nothing is sent. It is in "Advanced settings", and in "Doesn't run right?" when no fix is left.
- "Explain" in "Advanced settings" says what each part of a game's launch options does and which part is from Furokuya, and copies the line.
- "Microsoft's video files" is the last thing "Doesn't run right?" tries for videos, and a row in "Advanced settings". Protontricks downloads and installs Windows Media Player 9 for that one game. Furokuya copies the game's Proton folder first, so it can be undone, and what you saved in the meantime comes along. The folder from before the undo is kept until you delete it. They cannot be installed while the game runs with GE-Proton 11, because they can stop it there.
- On a desktop that makes text larger, such as KDE with a scale of 125%, switches, buttons and round corners are no longer cut off. Text has the size the window is made for there.
- "Library" on the page of a game works for as long as it is shown, also while the page asks something or installs the video files. It cancels a question, and what runs goes on.
- A message at the bottom of the window that something is done goes away after ten seconds. It stayed, and jumped up and down while the mouse moved over the games. Problems stay until you dismiss them.
- "Fix video" is gone from the window. It told a game to use Microsoft's video files without installing them. The background service still has it for other programs.
- The page of a game shows which engine it is made with, such as KiriKiri or Unity, and which Proton it runs with: the one you set in Steam, or else the one it ran with last. Furokuya only reads both. The engine comes from VNDB or from the game's files, so it is there without internet too. What is not known is left out.
- The page of a game has a new button, "Doesn't run right?". You say what goes wrong: videos, text, the start, the picture, crashes or speed. Furokuya suggests the likeliest fix for the game's engine, makes the change when you agree, and asks after you played whether it helped. A fix that helped stays on, also while the next one is tried. One that did not is undone. The button says how many fixes are on, and "Undo all fixes" shows what changes back before it does so.
- "Advanced settings" behind that button has the Proton version, the Japanese language, the older graphics mode and the launch options that Steam has for the game.
- "Older graphics mode" there has Proton draw the game with WineD3D (`PROTON_USE_WINED3D=1`), which helps against DirectX errors, flicker and crashes in some games. It can be slower.
- "Japanese language and time" there starts a game as on a Japanese computer (`HOST_LC_ALL=ja_JP.UTF-8`, `TZ=Asia/Tokyo`), for garbled text or games that refuse to run elsewhere. Furokuya puts a small starter of its own in the launch options for it and keeps what else is there. Only this first time needs Steam; later changes count at once. Turning it off takes the starter out again.
- "Proton version" there changes which Proton Steam starts it with, the same setting as in Steam's own Properties. "Undo" brings back what was set before. The page says first whether a change counts at once or when Steam closes: at once while Steam is closed, and while it runs when the Steam debugger is on. If it is off, Furokuya offers to turn it on, once.
- Furokuya is now under the GNU General Public License, version 3, instead of the MIT License. You can still use, change and share it for free, but a version that someone passes on must stay under the same license, with its source code. Versions up to and including 0.4.1 stay under the MIT License.
- Furokuya can change Steam while it runs without Decky too: new titles, new artwork and removed games are there right away. It asks once whether you want that, because it turns on the Steam debugger, which other programs on the device can then use as well (the guide explains the risk), and Steam has to be restarted once. "Steam" in Settings turns it on and off.
- A game you add while Steam runs has an icon, taken from its own program or else from its cover. Before, it had none, and an icon chosen on the artwork page never reached it. Games added earlier get theirs when Furokuya opens while Steam runs with the Steam debugger on; Steam shows it after its next start.
- Adding a game that Steam has already no longer asks to close Steam: the running Steam gives it the new title, and what is missing is filled in. Removing a game that is gone from Steam already does not ask for that either. Where Steam does have to be closed, the question and the log say why.
- Changes that wait for Steam to be closed are applied within about two seconds, also by an open window. Closing Steam, waiting a few seconds and starting it again is enough. Before, only the background service looked, every 30 seconds, and could miss a restart.
- Furokuya recognises patches that come as an installer made with Inno Setup, often a `setup.exe`, without a `patch.json`. It unpacks them without running them. Installers too new for that run with Proton. An installer inside a zip, 7z, rar or tar is handled the same way.
- The Director's Cut patch of the first *Muv-Luv* is installed under the file name the game looks for. Its installer renames that file, so unpacking alone changed nothing in the game. The game also keeps its own program, because the patch does not show with the older one it brings.
- `innoextract`, which unpacks those installers, no longer comes with Furokuya. It is downloaded from its official release and checked the first time a patch needs it. An installed copy stays in use.
- Settings has a new section, "Advanced". It says when Furokuya last fetched VNDB's list of visual novels, which it does by itself once a day, and "Update now" fetches it at once. When that has not worked for two weeks, a yellow line in the window says so.
- The list of visual novels that comes with Furokuya, for a first start without internet, is up to date again. It has 1,238 more games than the one from August, all the aliases for the search, and the engines.
- Moving over the library with the mouse or a controller no longer flickers. The picture of one game and the colour around the covers or the list fade to those of the next together. Before, they changed one after the other, and the plain background showed for a moment.
- Maximizing the window on the page of a game, or making it small again, no longer brings the library's bar back over the page, with a part of the picture that does not fit.

## 0.4.1 (2026-12-28)

- Settings, the pages for adding a game, the folder picker and the artwork page show the lake at night behind them instead of plain purple. It is dimmed, so the text stays easy to read.
- During an update, the window shows the closed workshop with Furoko's shadow behind the doors. This starts with the first update made from this version, since the old version still draws the window for its own update.
- The picture of Furoko opening the workshop stays until everything in view is painted: the buttons, the picture of the selected game and the covers or the list. On a Steam Deck it went too early, and grey buttons on an empty page showed for a moment. The picture goes away from below, so the page is never blank in between.
- A list with no games in it is no longer an empty purple page. Furoko stands in her workshop and says why there is nothing: no patch is ready, nothing is patched yet, no patches are missing, there are no backups, the search finds nothing, the games are hidden, or the library is empty. Buttons next to her lead on, such as "Show all games", "Clear search" or "Scan", also with a controller. While a scan still runs, she says that she is looking.
- An installation or update no longer stops halfway when a daemon of Furokuya ends at the moment the installer looks for it.

## 0.4.0 (2026-12-28)

- "Remove from Steam" works while Steam runs, in Game Mode too, when Steam's debugging connection is on, as it is with Decky. Before, the game stayed until Steam had been closed.
- The page of a game that is not from Steam has a new button, "Change novel" or "Find on VNDB". It says which visual novel the game is, at once and without closing Steam.
- After you choose a visual novel for a game you add, Furokuya shows its names on VNDB: English, Japanese and the aliases. The one you searched for is chosen already, and you can type another.
- "Change title" on the page of a game that is not from Steam opens the same list. The new title counts in Steam too: at once when Steam's debugging connection is on, else when Steam is closed.
- "Titles for games you add" in the Library section of Settings says which title a game gets when you pick none: English (the default), Japanese in Latin letters, or Japanese.
- Settings has a new section, "Game folders": name the folders with your games that are not from Steam, as many as you like, also on a memory card or a network drive. "Add a game" then shows the visual novels in them that are not in Steam yet, with cover, title and starting file. Tick the ones you want, and Furokuya adds them in one go. Nothing is added without a tick, and the games themselves are never changed.
- Furokuya guesses better which file starts a game: it knows the usual engines of visual novels, such as Unity, Ren'Py, KiriKiri and RPG Maker, and leaves out helper programs such as `notification_helper.exe`.
- A title, visual novel or starting file you correct is remembered for that folder, and so is "Not a game".

### Start

- While Furokuya starts, the window shows Furoko opening the workshop instead of an empty page. The picture is there before the library is read and goes as soon as the first covers are painted, so nobody waits for it. The bar at its lower edge moves with the steps of the start. Any key or button takes the picture away.

### Library

- The list view has a new look. Names stand on the left with a small cover each, and the selected game fills the right side with its picture, title and status and with the button for its next step, as above the covers. A round sign marks the games with a patch. A game without a wide picture shows its cover there, without the title on it.
- Furokuya starts faster, above all on a Steam Deck. The library is complete in about half the time and the window hardly stands still meanwhile. The titles of all visual novels are worked out once and kept in `~/.cache/furokuya/titles.json`, covers are read in the background, and the result of a scan is shown before VNDB has answered.
- A scan keeps the covers that are on the screen instead of drawing every one again.
- A non-Steam game is also recognised when its title has "and" where VNDB has "&", or the other way round.
- Furokuya looks up the non-Steam games you added on VNDB when its downloaded list does not have them: that list has only visual novels with a Steam release. Only an exact title or alias that a single visual novel has counts. VNDB gets the titles of those games, and the answers are remembered.

## 0.3.0 (2026-12-28)

### New name

- VN Patch Manager (VNPM) is now called Furokuya (付録屋), with a new icon, logo and Steam pictures. The code, the command (`furokuya`), the folders, the user service (`furokuya.service`), the daemon's socket and the files next to your games have the new name too.
- The installer moves an installation of VNPM once, while Steam and VNPM are closed: settings, covers, LunaTranslator with its settings and history, patches, backups, and VNPM's own names in Steam. The Steam entry keeps its id, and with it its Proton prefix. A Steam picture you picked yourself stays.
- A plugin for the Quick Access menu has to use the new socket, `$XDG_RUNTIME_DIR/furokuya/furokuya.sock`.
- The repository is https://github.com/xjmac/Furokuya now. The installer goes on working if it gets another name.

### Updates

- Furokuya updates itself from the window, also with a controller in Game Mode. When there is a new release on GitHub, the window says so, and the new section Updates in Settings shows what is new. "Update and restart" gets the new version ready while the window is open, then closes it and opens the new one. Until then it can be cancelled, and a failed update leaves the installed version as it was.
- Only numbered releases are offered. Furokuya asks GitHub at each start, which can be turned off.

### Furoko

- Furoko, who works at Furokuya, is in the window now. A game without art gets one of six covers with her instead of a letter, and always the same one. Selected, it has her large at the top. These pictures are only in the window: Steam's art stays as it is.
- The glowing mark on her headphones is a cat's head, like the one on her handheld, in every picture of her in the window, in the logo and in the Steam pictures. The app icon stays as it was. The installer puts the new Steam pictures in place of its own old ones. A Steam picture you picked yourself stays.
- The first page has a new picture with her in it, the new logo, and links for a network share and for a game that is not from Steam. It says that Furokuya is free and comes with no games or patches.
- The line under the logo on the first page is now "Your visual novels, patched and ready to play".
- The page of a game shows her while a patch is applied, when it is done, when it failed, and when Furokuya asks which game a patch is for.
- When a patch is done, the page says "All patched!", how many files were done and whether there is a backup, and leads back to the library.
- When a patch fails, the page itself says why and whether the game was changed, with "Try again" and "Show details". A dialog appears only if you left the page.

### Library

- The search in the library also finds a visual novel by its other titles and its aliases on VNDB: "Funbag Fantasy" finds Kyonyuu Fantasy. "Search VNDB" did already, and now shows the name it was found by.
- Add-ons no longer stand in the library beside their game. "Sample VN - Season 1" with two more seasons as DLC is one cover now, "Sample VN", and says which seasons are installed with it. Steam's own files say what is an add-on, so this works offline.
- Separate games that share a page on VNDB, such as the chapters of one novel, have one cover too. It opens the one you opened last, or else one with something to do. The page of the game has a button for each of them, and L1 and R1 (F1 and F2) go through them. Each keeps its own patch, backup and folder.
- A patch named after an add-on ("Sample VN Season 2"), or with the add-on's id in its `patch.json`, goes into the game that holds the add-on. When there are several patches for one such game, Furokuya asks which one to use.
- You can hide a game: "Hide from library" on its page. The new filter "Hidden" is there while any game is hidden, and "Show in library" puts a game back.
- Settings has a new section, "Library": show Japanese and Western visual novels together, only one kind, or each in a library of its own. Separate libraries have a row above the filters to switch between them. Furokuya goes by the language a visual novel was written in, as VNDB knows it.
- A non-Steam game is also recognised by its title on Steam, its titles in other languages and its aliases on VNDB, not only by the title VNDB uses, which is often the Japanese one in Latin letters. Such games no longer stand under "Other", and they get their VNDB details.

### Playing

- The page of an installed game has a Play button, also when there is no patch for it. It starts the game through Steam, non-Steam games too.
- In the library, the button of a game with nothing to patch says "Play" instead of "Open" and starts it. X does what that button says, and the bottom bar names it. "Re-apply" is on the page of the game now.

### Patches

- RAR5 patches install again. Every file in them was mistaken for a link and refused.
- Patches replace the right files when their names differ from the game's only in case, instead of putting a second file next to the original that the game may never read. `\` in `patch.json` works as a folder separator.
- A patch that installs nothing is no longer reported as applied: an empty folder, an empty archive, a patch without steps, or an archive from which `7z` left out a file. When a Windows installer changes no file, Furokuya says so.
- Files from one archive of a patch no longer end up in the step of the next one.
- An archive or installer with a password gives a clear message at once, where `7z` used to wait for an answer nobody could give.
- A link in a patch folder that leads out of it is refused. It could copy private files into the game.
- Windows installers get the game folder without quotes around it (`/DIR={game_dir_win}` in `patch.json`). The quotes became part of the path, so the installer could not write to the game.
- Windows installers: Furokuya uses the Proton build Steam uses for the game, waits for a second program that does the real work, sets up a game that was never started, and does not run while other programs use the game's prefix. It never stops a program the installer did not start.
- A patch with a Windows installer uses the right Proton prefix for a non-Steam game, and does not run when the Steam folder is not found.
- A patch with a Windows installer is refused when the game's Steam library is not known. `.patch_applied.json` says when an installer ran (`proton_action_ran`).
- A second patch on top of the first: Furokuya names the files of the first one that stay.
- An SMB share that stops answering ends the job after 60 seconds, and the game stays as it was. The job used to hang.
- Ctrl-C or a closed terminal no longer ends `7z` or `innoextract` in the middle of a job. The daemon finishes the job on SIGHUP as it does on SIGTERM.
- When a patch fails, the message names the file as it is in the patch folder and gives the reason `7z`, `innoextract` or Proton gave, instead of only an exit code or a temporary folder.
- A patch whose folder is gone fails before the game is copied. A patch without an app id uses the one of the game.
- `7z` listings stop after 5 minutes and extracts after 15. An archive or unpacked tree over 100,000 files or 32 GiB is refused. The next apply removes a leftover `.furokuya-stage-*` directory beside that install. Backup creation logs its progress and the final file count.
- Working copies that hold read-only folders are deleted afterwards. They used to fill the cache.
- `.patch_applied.json` records the patch source path, the action list, and a sha256 of each source file. An older tracking file still marks the install patched. A matching file size and `ReadMe-Install Instruction.txt` do not.
- The video fix changes the prefix the game uses and not an old one in another library, finds existing overrides in any spelling, keeps text that is not UTF-8, and never keeps a cut-off registry backup.

### Finding patches

- Patches go to the right game. The part number in a name counts in every form (`Vol. 2`, `Part 2`, `II`, or just `2`), so a patch for one part is no longer offered for another. Names such as `SampleVN_R18patch.zip`, `[English] Sample VN v1.2.zip` or `Sample VN Uncensor Patch` are recognised.
- A lone `.part2.rar` is no longer taken for the whole patch of a game. Furokuya asks, or says that the first piece is missing.
- When a patch still fits several games, its game page asks which one it is for. Furokuya remembers the answer, and you can change it.
- The footer says "more than one game" only about a patch that fits several.
- A `patch.json` always wins over a folder Furokuya only recognised by its name. One with a mistake is reported with the reason; it used to stop the scan, or the whole window.
- [docs/PATCH_JSON.md](docs/PATCH_JSON.md) explains how to write a `patch.json`, with an example of every step.
- Folders with several archives for one game: the page names the ones that are not installed. Every type Furokuya can unpack is found, such as `.tgz`, `.tar.xz` and `.part1.rar`, also in capitals. Japanese readmes are read in their own encoding.
- A patch folder or share that cannot be read no longer looks like an empty one: the patches found before stay, and the footer, `--list` and the daemon say why. `~` works in the patch folder.
- A NAS that freezes during a scan no longer blocks every later scan. Furokuya gives up after 30 seconds. Scans of a share ask the server far less and do not follow links.
- A changed SMB username or password is used at once. The server may be typed as `\\nas` or `smb://nas`.
- An SMB share needs a username now. For shares without accounts there is the new setting "Guest login", off by default.

### Backups, restore and saves

- A full backup of the game is a choice now, because it takes as much space as the game. Before the first patch Furokuya asks, with the space it needs and the space that is free. It suggests none for Steam games, which Restore via Steam repairs, and a light backup for all others, which could only be installed again. "Don't ask again" remembers the answer, and the new section Backups in Settings changes it for each kind of game.
- New: a light backup keeps only the original files a patch replaces or deletes, so it is usually small. "Restore backup" takes the patch out with it and leaves everything else in the game as it is. After a Steam update it is not restored, because it would mix two versions of the game.
- Saves are safe from patches: a patch that ships save files never overwrites yours, and more save names are recognised (`Save Data`, `savegame`, `sav`, `UserData`, `*.sav`, LiveMaker, RPG Maker, NScripter). Art in folders such as `gui/save/` is no longer mistaken for saves.
- A restore keeps your version of original files you changed, linked save folders, and saves written while it runs. Files it moves are named in a dialog and in the daemon's `notes`.
- Furokuya refuses to patch or restore while the game is running (`game_running` for daemon clients).
- A game that Steam is updating or checking is not patched or restored. If an update was cut off, Furokuya asks first.
- Furokuya says before a patch or restore starts when a drive is too full, and you can try anyway. `innoextract` may take 15 minutes, as `7z` may.
- Backups now include the game's own links and empty folders, and files with unusual names can be restored. A folder that cannot be read, an empty game folder or a damaged backup list stops the action instead of losing files. Older backups still restore.
- A game survives a crash or a power loss in the middle of a patch or restore. New files are written to the drive before the old copy goes, and a game that lost its folder is put back by the next scan. The window used to say "Game not installed", and nothing was repaired.
- A damaged or incomplete backup is no longer used, taken for a good one or deleted. While a backup cannot be read, Furokuya stops and says so instead of acting as if there were none.
- A backup taken while a patch was in the game is no longer called the original game. A patch whose files are partly the same as the game's own no longer makes a good backup look patched.
- After an older backup was restored over a Steam update, a later patch no longer takes the older files for the new version.
- A patch or restore keeps the permissions of the game's folders and the executable bit of launchers. After a patch only you could open the game folder, and native Linux games could lose the right to start.
- Restore via Steam no longer takes away files of a game that was never patched, or files a Steam update brought. It is refused for games that are not from Steam. It says when Steam could not be opened, where it used to report success, and it keeps a backup until Steam has started.
- For a non-Steam game without a good backup the messages say to install it again. They named Restore via Steam, which is refused for it.
- Non-Steam games: the window asks once whether the folder holds only that game. Shared folders such as `Downloads` are refused. The daemon reports `game_folder_unconfirmed` or `game_folder_refused`.
- The game page says in one line how many files and earlier copies of a game Furokuya left on the drive and how much room they take. A button next to it explains what each one is, where it is, and whether it can go.
- Old copies with read-only folders are deleted completely. What is left is named, also after a failed action, and notes about moved files appear only when the files were really moved.
- Two Furokuya actions on one game no longer run at the same time after a cache cleaner deleted the lock file they waited for.
- A `.backup` folder that Furokuya did not create is left alone, a game folder that is a link stays a link, and a patch file can no longer replace a game folder that holds files.

### Steam files and shortcuts

- Furokuya no longer changes Steam's files while a Flatpak Steam runs. It did not notice that one before. "Exit Steam and apply" now closes the Steam that is really running, native or Flatpak.
- Steam's files are safer: Furokuya checks right before each write that Steam is still closed and that nothing else changed the file, two Furokuya processes can no longer overwrite each other's changes, a file that is a link stays a link, and a file Furokuya could not write back without losing something is left alone. A shortcut that spells its fields differently is recognised instead of being added twice.
- Backups of Steam's files carry UTC time, a failed copy leaves no half backup, and the backup just made is never the one that is cleaned up.
- Changes made in Game Mode are no longer lost when Steam starts again at the wrong moment, when Furokuya is stopped half-way, or when their file is damaged. They go only to the Steam account that made them, are applied in order, and never undo something newer. The daemon applies them within half a minute after Steam closes, not only when it starts. If one fails for good, it is dropped and the window says so; do the action again then.
- After such changes were applied the library is read again and the message stays visible.
- "Stop waiting" ends the wait for Steam at once and says that Steam may still close.
- Non-Steam games keep their saves: updating or replacing a shortcut no longer gives it a new id, after which Steam started the game with an empty Proton prefix. That also holds when its title changes. Shortcuts that older versions changed keep the id they have now; [the guide](docs/GUIDE.md#changes-to-steam) says where the old saves are.
- A non-Steam game is now known by the id Steam uses for it. For a game you added in Steam itself, the LunaTranslator option, the art and the video fix used to go to an id Steam does not know. Covers, art and patch files stored under the old id are taken over.
- Shortcuts are recognised by the path of their executable. Furokuya asks before it replaces a different one, replaces only the one it showed, also when the change is applied later, and removes nothing when it cannot tell which one is meant.
- A non-Steam game you add with Furokuya is always in the library. It was added to Steam, but Furokuya only listed it when its title was exactly that of a visual novel VNDB knows. If a game you added before is still missing, add it again: its shortcut is kept.
- A non-Steam game on a mounted network folder stays in the library, as not installed, while the network drive does not answer. It used to disappear.
- Only the non-Steam games of the Steam account in use are listed.
- Non-Steam shortcuts and their art go to the active Steam account only. The app's Add and Remove, and the installer's own Furokuya shortcut, no longer write to every profile under the Steam folder. With several profiles and no recorded login, nothing is written and a message explains why.
- Steam libraries: a damaged list, a damaged entry or a missing drive no longer hides the games of the others, the older file format is read, and a Flatpak Steam is not mixed up with a native one. A game whose folder was deleted is shown as not installed.
- Adding a game: a catalogue title is used only when it clearly fits the folder's name (a folder called "Killing Game" became "NG"), and the window asks which file starts the game when several could.
- Games can be added while Steam runs, also in Game Mode, and are in Steam within seconds. With Steam's debugging connection on, as with Decky, they have their title and cover at once. Otherwise Steam calls them after their file until it has been closed once.

### Art and VNDB

- When you add a game, you can search VNDB for it by name or number and choose the right visual novel. Until now only novels with a Steam release were found. The choice is remembered, so the library shows its cover, rating and details under any title.
- The library lists every game in your Steam library that has a page on VNDB. It used to list only those with an English 18+ patch on VNDB. A game without one says "No patch known" and comes after those you can patch. The same goes for the daemon's `scan_games`, and for non-Steam games with the title of such a novel. A DLC that only patches a game is not listed as a game of its own.
- Steam grid art is replaced in place with no backup. A manual pick overwrites the grid file atomically (temporary file in the same folder, then rename). Furokuya no longer creates `grid-backups`; folders left by earlier versions are not deleted.
- Steam art: a game that is added again gets its art back, removing one deletes its art in every format, and reinstalling Furokuya keeps the art you picked for its own shortcut.
- The artwork browser no longer says "Applied" when the picture did not reach Steam because it is not known which account is in use. It says whether Furokuya kept the picture for its own pages, and what to do.
- Covers and heroes: a login page or another file that is no picture is no longer stored as one, and a damaged file in the cache is fetched again. Downloads have a size limit and a deadline, and a small file that would unpack to gigabytes is refused before it is opened.
- A scan without a network no longer stops the search for heroes for a week, and no longer waits for each game.
- A game with only a wide Steam picture gets the header instead of a tiny capsule, and is not searched again at every scan.
- Art that is searched by name is that of the game. The first result used to be taken, also when it was a sequel or another game. Titles in other languages and names of editions are understood.
- "Include adult artwork" and "Include animated artwork" now count for automatic downloads and for VNDB covers, too. A new shortcut gets art from SteamGridDB as well.
- The artwork browser says when SteamGridDB refused the key, got too many requests, has a problem or could not be reached, and shows the Steam and VNDB pictures. It used to say "No artwork found".
- A SteamGridDB key with a space or line break in it is refused in Settings, and the key no longer ends up in the log.
- PNG and WebP pictures are no longer all called animated, and animated art has a card in the artwork browser.
- VNDB data is renewed: ratings, titles and patches follow VNDB, withdrawn patches go, and old records are asked about again. An empty or damaged answer no longer blocks syncing for a day, and one bad entry no longer stops the rest.
- A game that Furokuya patched or backed up stays in the window and in `scan_games` when VNDB no longer lists its patch, so you can restore it.
- With many unknown games, each scan asks about others instead of the same 15.

### LunaTranslator

- Optional LunaTranslator support: Settings can download the official x64 GitHub release on request, verify size and sha256, and install it under `~/.local/share/furokuya/lunatranslator/`. A game-page button launches through `~/.local/share/furokuya/bin/luna-launch`, and a confirm-gated per-game toggle can write a Steam launch option (with a timestamped config backup). LunaTranslator is GPLv3, not bundled, and not a Furokuya dependency.
- LunaTranslator's settings and history survive every update and removal, also an interrupted one: its `cache` folder with the translation history used to be deleted. When two versions of a file exist, both are kept and Furokuya names the folder. "Delete settings" says that the history goes too.
- LunaTranslator settings that you kept when you removed it can be deleted in Settings.
- Furokuya does not update or remove LunaTranslator while it runs, and stops a download that grows too big.
- "Launch with LunaTranslator" starts non-Steam games. It passed Steam an id that starts nothing.
- "Launch with LunaTranslator" starts the game once, also on a double press, and not during a job. A failed start says why.
- A game started with LunaTranslator could stay "running" in Steam after you closed it, with one processor core busy. That happened when another program ended at the wrong moment.
- "Launch with LunaTranslator" waits up to 20 minutes for a game that starts late. When the game runs without LunaTranslator, the window says why.
- LunaTranslator starts once when both the button and the Steam launch option ask for it, closes when the game is stopped from Steam, and the game's exit code reaches Steam.
- The LunaTranslator wrapper stays until the game has ended, also when a second stop signal comes at the wrong moment. Rarely it used to end while the game was still saving.
- An existing LunaTranslator wrapper is brought up to date when Furokuya starts or is installed again.
- Launch options: only Furokuya's own LunaTranslator wrapper is removed, as a whole word. Options such as `bash "…/luna-launch" %command%` are left working and reported instead of being broken, and options that never had the wrapper are not touched.
- The LunaTranslator launch option is refused on Flatpak Steam, is added only for the active Steam account, and is never added when the wrapper is missing or LunaTranslator was removed in the meantime.
- In Game Mode, trying to remove LunaTranslator while it runs no longer clears every game's launch option later.
- With customtkinter 5 the LunaTranslator switch on the game page showed "off" for a game that has the launch option.

### Window and gamepad

- The selected game fills the top of the library with its picture, its title, its status and the button for the next step, and the colour around the covers comes from that picture. The buttons above it lie on the picture without a block behind them. The covers below are smaller and without text: a round sign marks a game with a patch, pink for one that can be patched now and light for a patched one. The mouse selects a cover by resting on it. The list, and a window too low for this, look as before.
- The bottom bar names the buttons of what you use: the keys after a key or a click, the buttons of an Xbox pad or Steam Deck, or the signs of a DualSense (PS5) or DualShock pad after a press on one, also when Steam passes it on. It used to show the buttons of an Xbox pad as soon as a pad was connected.
- Closing the window while a job runs no longer cuts the job off. Furokuya offers to close when the job is finished, and stays open if it fails or has a question. A closed terminal, a logout or Ctrl-C lets the job finish too.
- A failed patch, restore, video fix or shortcut change opens a dialog instead of only a line in the footer, and the game's status is read again.
- Scans, cover downloads and jobs no longer get in each other's way: slow covers do not hold up a scan or a patch, a scan that began before a patch does not show the old status, and the messages in the footer stay until you could read them. Pressing Scan during a scan says that another one follows.
- An open window notices when the daemon patched or restored a game, or applied changes that waited for Steam.
- The page of a game has a new look and always fills the window: its picture across the top, a strip in the colour of its status with the button for the next step, the story on the left and the other actions on the right.
- While Furokuya patches, the page of the game shows the four steps, the number of files done and in total, and a bar with the percentage. The footer says the same while you look around the library.
- When a patch fits several games, you choose the game by its cover.
- "Remove from Steam?" is asked on the page itself, with "Keep it" chosen at first.
- Questions on the game page cover the whole window, and no longer vanish or start something else when the window is resized or the library is read again. The focus stays on the same action, and never lands on "Apply patch" by itself.
- The page of a game that is gone from the library closes and says so.
- List rows fill the window after a change from posters.
- The library stays where you scrolled it when a page closes or the list is rebuilt, and the game you opened has the focus.
- The game page shows developer, release date, length and synopsis from VNDB. Furokuya asks for them when you open the page and sends only the VNDB id. `developer` and `released` in the daemon's `scan_games` come from there, too.
- The buttons of the game page stay where they are when the synopsis from VNDB arrives. When the line about older copies or the end of a scan does move a button, it takes no tap for the first 0.6 seconds, so a tap meant for another one does nothing.
- The open game page no longer jumps to the top when a scan ends. An opened synopsis or "Details" stays open.
- When a scan makes "Apply patch" appear on the open game page, it takes no press for the first 0.6 seconds. A tap meant for the button that was there would have started the patch. The same holds right after a press on a card opened the page, so pressing twice no longer starts the patch.
- When a new save stops a patch or a Restore via Steam, the message says that nothing was changed and what to do. The daemon's `restore_via_steam` gives it as `error`; it gave none.
- The buttons of the question before Restore via Steam stay in place when the free space it needs is known.
- "Open on VNDB" and "Get the patch" appear only when there is an address. On a desktop without a browser the link is shown instead of nothing.
- Dialogs are a band across the window: yellow for a question, red when something went wrong. Behind one on a game's page stands the game's picture.
- Dialogs, the page that adds a game and the artwork browser fit small windows: long texts scroll, with the wheel, a finger or the pad, and the buttons stay in sight.
- Adding a game starts with the file picker. One page then shows the cover, the title in Steam, what VNDB knows about it and the file that starts the game, and all of it can be changed there. A title taken from the name of a folder keeps its capitals ("VN" became "Vn").
- The page that adds a game and the artwork browser can be closed at any time. What was started goes on, and the result is said in the footer, or in a dialog when it failed. Closing one used to leave the pad without effect in some cases.
- The artwork browser fills the window. The kinds of pictures are on the left (L1 and R1 change between them), each picture is shown whole and as soon as it is there, a press puts it in place, and the one you chose is marked "In use". A search that ends later no longer hides what became of that picture.
- The artwork browser looks for art when it opens, shows up to 60 pictures instead of 36, and applies one at a time. The last pick for a slot counts, and picks for other slots are no longer lost.
- Adding a game says at once when a folder has no program that starts the game, before it asks to close Steam.
- A new file picker fills the window and works the same with the pad, a finger and the mouse. The places are on the left (L1 and R1 change between them), "Use this folder" is always the first row, and B goes back to the folder you came from. It replaces the system's picker in Desktop Mode too.
- The file picker suggests folders with archives in them, or folders that look like games, so that two presses of A are often enough. It shows the archives of a folder before you choose it, and pictures as pictures, the newest first.
- Patches on a network share: enter the server, the share and the login once, then pick the folder on the share like any other. Settings leads there too, and can change the login.
- Settings is a page that fills the window, with the sections Patches, Backups, Artwork and LunaTranslator (L1 and R1 change between them). Every change is saved at once, so there is no Save button to forget. The patch folder is chosen in the new picker instead of typed, and the page says how many patches are in it or why it cannot be read.
- In Game Mode, a tap on a field in Settings or on the page that adds a game opens the on-screen keyboard.
- The window has a new look: plum surfaces, a pink main button and the font Zen Kaku Gothic New. Every game shows its status on a coloured strip (pink for Ready, light for Patched, violet for Missing), with "Backup" and the rating beside it, and the button hints are drawn as buttons.
- The library is new. One bar at the top has the filters with their numbers, search, the order, the view, Scan, Add and Settings, so a second row of covers fits on a Steam Deck. The covers are larger and carry the status on a strip, and the list shows a slice of each cover.
- The library starts from A to Z, and keeps the order you used last. The other orders are Z-A, Rating and "Ready first", which puts the games that can be patched now at the front.
- The large picture and the title at the top are there again when you go from the list back to the covers.
- Without a patch folder Furokuya shows a page that explains what to choose. It leads to a network share, to adding a game and to Settings as well.
- While Furokuya works, a thin line moves above the bottom bar. A problem shows in a yellow strip across the window, with a button that opens Settings or dismisses it. A long message is no longer cut off.
- Steam Deck: text and round corners are smooth. The Python that Furokuya brings along could only draw a coarse bitmap font. It is replaced when you run the installer, or `./start.sh`, again.
- The empty search box says "Search titles".
- A search opened in the first half second after the start keeps the focus.
- Gamepad: "Choose folder" on the first-run page and "Dismiss" on the notice about damaged settings can be reached.
- Gamepad: when L1 or R1 leads to a filter without games, only that filter is marked. The button that had the focus before stayed marked as well.
- Gamepad: buttons, triggers and sticks are recognised on more pads (PlayStation, Nintendo, Bluetooth). Stick noise, a second pad or a change of the system clock no longer interrupts a held direction.
- Leaving the search box with the pad ends typing there, and the on-screen keyboard no longer comes back when the window gets the focus. Keys pressed in the open sort menu no longer act on the library.

### Settings file

- A damaged settings file is known to the window and the daemon, whichever finds it first. The window could start with default settings without a word and save them. If the daemon still has your settings, it puts them back.
- Two windows, or the window and the daemon, no longer write their old settings or VNDB data over each other's changes. A settings file that others could read is made private.
- `config.json` is replaced through a temporary file. A crash mid-save leaves the previous settings. The file stays mode `0600`.

### Daemon and command line

- The daemon's socket file appears only once the daemon answers on it. A program that connected in the instant before was refused.
- The daemon stops reliably. A stop during its start is not lost, a stop no longer lets a waiting patch begin, it stays up for three seconds after the last job so its result can be read, and a second Ctrl-C ends one that is stuck. It keeps running when files or threads are short, and two daemons can no longer delete each other's socket.
- Every job of the daemon ends, a cancelled one never starts to change the game, and "Fix video" gives up after four minutes when the game or its Proton prefix is busy. It used to run into its time limit and block the next job.
- Every job has a time limit: 4 hours for a patch or a restore, 15 minutes for a scan. After a timeout no other job starts until the stuck one has ended. A job can be cancelled until it begins to change its game.
- The daemon accepts at most 64 waiting jobs. A further long call fails with `job queue is full` and is not stored. The job already running does not take one of those slots.
- The daemon notices what the window learned from VNDB, and a job keeps the settings it began with.
- A patched game that is no longer in the VNDB data can still be restored through the daemon.
- The daemon's Restore via Steam says at once that a game is not from Steam. It used to ask for the folder to be confirmed first, and refused after that.
- The exit codes of `furokuya --daemon` changed: 10 another daemon runs, 11 started as root, 12 no socket, or the home folder cannot be used, 13 the socket stopped working. 1 and 2 were also a crash and a mistyped option.
- `furokuya --daemon` says so in one line when the home folder is missing or cannot be written to. It used to end in a traceback.
- `~/.cache/furokuya` is mode `0700`. If the daemon cannot set the socket to mode `0600`, it logs the failure and keeps listening.
- Command line: exit codes are usable in scripts (1 failed, 2 mistyped, and 3 when `--list` could not read the patch folder), errors go to stderr, and a mistake never opens the window. `--export-licenses` leaves out games without a name and says how many, and only you can read the file.
- `furokuya`, `furokuya --list` and `furokuya --sync-vndb` say so in one line and exit with 12 when the home or cache folder is missing or cannot be written to. They used to end in a traceback.
- `furokuya` without a display says so in one line. It used to end in a traceback.
- `furokuya --list` and other commands print to where they are called from, also into a pipe or a file. They used to print into `furokuya.log` there. The daemon of the user unit writes to the journal, and never opens an error window.
- Relative paths given to `furokuya` are those of the folder you are in.

### For the Decky plugin

`docs/IPC.md` has the details.

- The Decky Loader plugin moved to the standalone local project `decky-vnpm`. This repository keeps `furokuya --daemon` and documents the socket contract in `docs/IPC.md`.
- The daemon starts `restore_via_steam` and `fix_codecs` without a question, so the plugin has to ask the user first.
- `app_id` of a non-Steam game is the id stored in its shortcut, and `add_shortcut` has the new fields `replace_exe` and `replace_appid_32`.
- New fields for waiting Steam changes: `account`, `steam_root`, `waiting_for`, `failed` and `waiting`, and the method `steam_failures_dismiss`.
- New: `patch_source` in `get_status` and in finished scan jobs, `patch_questions` in `scan_games`, the method `choose_patch_game`, and the error codes `patch_ambiguous` and `patch_source_unavailable`.
- New: the error codes `backup_damaged`, `backup_unreadable`, `not_a_steam_game`, `not_enough_space`, `steam_updating` and `steam_update_unfinished`, the warning `backup_not_original`, the field `backup_unreadable`, and the parameters `ignore_space` and `ignore_update`.
- `apply_patch` answers `backup_choice_needed` when the user has to say which backup to save, and takes the answer in `backup`: `none`, `light` or `full`.
- Requests with missing or wrong parameters get the error `-32602`, where many were accepted before. New: the error codes `game_not_installed` and `game_not_listed`; `app_id`, `queued_at`, `started_at` and `finished_at` in job records.

### Installing and uninstalling

- The installer makes the new version complete beside the installed one and then swaps it in. A failed download, a full disk or an interruption leaves the old version, or is finished at the next start. It used to overwrite the files of the running version first.
- The installer waits for an open Furokuya window and stops the daemon after its running job, then starts it again. It does not download 7-Zip again when it is up to date, and lists what failed at the end with exit status 1.
- The installer removes Furokuya's own `7z` when that does not run, cannot be downloaded again and the system has a working one. It said that Furokuya uses the working one, and Furokuya went on with the broken one.
- The installer downloads 7-Zip again when an interruption left an empty `7z`. It took that for a working one.
- The installer no longer stops the daemon of another home folder that is just starting.
- `curl … | bash` always installs from GitHub. Started in a folder that held a `furokuya` folder, it installed that one. Install folders with spaces, `%`, `$` or quotes in their path work.
- An installed copy knows its version and commit (`0.2.0+g1234567`).
- Several VNPMs that start at once with a damaged Python environment no longer break each other's repair. A daemon that cannot repair it offline tries again after 10 seconds, and later only every 10 minutes.
- `start.sh` keeps a working `.venv`, also with packages you added, and repairs one whose Python or pip is gone. A failed update leaves the old one. Stopping the script stops Furokuya.
- `start.sh` installs the same pinned packages as the installed launcher. The Python runtime download is unpacked into a temporary folder and moved into place, so an interrupted unpack no longer leaves a broken runtime.
- The bundled `innoextract` was compared with the official 1.9 release and is identical. Its checksum is recorded and tested.
- Furokuya installed with `pip` has the offline VNDB list, the window icon and the list of pinned packages. They were missing.
- Uninstalling no longer leaves a dead Furokuya shortcut or launch option in Steam. The script now really cleans Steam (its helper used to fail unnoticed), covers every Steam profile, and deletes nothing while Steam runs or while Furokuya's shortcut cannot be removed. When something cannot be deleted it finishes the rest, exits with status 1 and lists what is left.
- Uninstalling keeps the art of Furokuya's shortcut when another shortcut in that Steam profile has the same app id.
- The uninstaller stops the daemon before it cleans Steam, so the daemon cannot put anything back, and starts it again if nothing was deleted.
- The uninstaller keeps LunaTranslator's `userconfig` and `cache` unless you pass `--purge`, refuses unknown options, does not empty an install folder that is a link without asking, and leaves a `~/.local/bin/furokuya` of another program alone. So does the installer. A cut-off download of either script does nothing.

### Development

- The tests run without a display and need no `xvfb-run`; the ones with a window are skipped then. CI also runs them on Python 3.10 with the oldest packages Furokuya allows, and checks the shell scripts.
- CI runs the tests four at a time.
- pyright checks the whole package, and mypy all of it but the window. Most modules have a floor for their test coverage. `uv.lock` pins the packages for development, and CI rejects a stale one.
- Importing the `furokuya` package no longer runs git.
- `scripts/convert_steam.py` is gone: Steam removed the list of apps it needs, so it always failed. Use `furokuya --export-licenses` or `scripts/convert_offline.py`.
