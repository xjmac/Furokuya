<h1><img src="docs/pictures/scene-title.jpg" alt="Furokuya (付録屋): your visual novels, patched and ready to play. Furoko: Welcome! You bring the patch, I put it in. What do you need?"></h1>

<p align="center">
  <a href="#install-furokuya"><img src="docs/pictures/choice-install.png" width="440" alt="Install Furokuya"></a><br>
  <a href="#patch-a-game"><img src="docs/pictures/choice-patch.png" width="440" alt="Patch a game"></a><br>
  <a href="#something-went-wrong"><img src="docs/pictures/choice-wrong.png" width="440" alt="Something went wrong"></a><br>
  <a href="#what-else-can-you-do"><img src="docs/pictures/choice-more.png" width="440" alt="What else can you do?"></a>
</p>

**Furokuya (付録屋) looks after your visual novels, and patching them is what it does best.** It finds the patches you have, matches each one to its game, applies it, and can put the original game back. It also runs Windows installers with the game's own Proton, and **Doesn't run right?** looks for a fix when a game crashes, shows garbled text or plays no videos there.

Around that, it gathers the visual novels in your Steam library, and the ones you add yourself, in one place that works as well with a controller as with a mouse. It also changes their artwork and starts them.

It is free and runs on Linux, with SteamOS and handhelds as the first priority. It does not provide or download games or patches; you bring your own.

Furokuya is made with AI assistance, both the code and the artwork.

## Install Furokuya

![Furoko: One line in a terminal and I am in your Steam library.](docs/pictures/scene-install.jpg)

Close Steam. On a Steam Deck, switch to Desktop Mode. Then run this in a terminal:

```bash
curl -sSL https://raw.githubusercontent.com/xjmac/Furokuya/main/install.sh | bash
```

It downloads about 100 MB, needs no root access, and runs on any Linux from about 2022 on. Later, Furokuya tells you when there is a new release and updates itself, from **Settings > Updates**. The guide has [more about the installer](docs/GUIDE.md#install-and-update) and [how to uninstall](docs/GUIDE.md#uninstall).

## Patch a game

![Furoko: Pick a game, press Apply patch. That is all you do.](docs/pictures/scene-patch.jpg)

1. Put your patches in one folder, or on a network share, and choose it in Furokuya.
2. Pick a game that says **Ready to patch**.
3. Press **Apply patch**. Furokuya asks which backup to save first. A light one keeps only the files the patch replaces.

![Furokuya's library, with a game that is ready to patch](docs/pictures/library.jpg)

## Something went wrong

![Furoko: Don't worry! We can get your original game back.](docs/pictures/scene-wrong.jpg)

| What happened | What to do |
|---|---|
| The patch failed | The page says why. **Try again** once that is fixed |
| The game does not work with the patch | Open the game and press **Restore backup**, or **Restore via Steam** if you saved none (Steam games only). Your saves stay |
| The backup is missing or damaged | Press **Restore via Steam** to repair the game (Steam games only) |
| A game does not start or run right: black videos, garbled text, crashes, or it is slow | Open it, press **Doesn't run right?** and pick what goes wrong. Furokuya tries one fix at a time and undoes those that don't help |
| You know which setting it needs | **Doesn't run right?**, then **Advanced settings**, has the Proton version, the Japanese language and the older graphics mode |
| Nothing helps, and you want to ask someone | **Save error log** there makes a file with how the game is set and what Proton noted. Close the game before you save, so that the log is whole. Your names and folders are taken out, and nothing is sent |
| You picked the wrong .exe when you added it | **Doesn't run right?**, then **Advanced settings**, then **Change** picks another. Artwork, Proton version and saves stay |
| You saved over something, or a patch spoiled your saves | Open the game and press **Saves**. Furokuya backs them up after you play, and **Restore** goes back to an earlier one |
| A game is not listed | Furokuya lists every game in your Steam library that has a page on [VNDB](https://vndb.org). It fetches the list of them once a day, and that list is made once a day, so a page that is new can take a day or two. **Update now** is under **Settings > Advanced**. Add other games with **Add a game** |

## What else can you do?

![Furoko: What else can I do? Let me think…](docs/pictures/scene-more.jpg)

- Unpack zip, rar, 7z and tar patches and many `setup.exe` installers (also when they are inside an archive), and run other Windows installers with the game's own Proton
- Start your games with **Play**, patched or not, and end one that hangs with **Stop**
- See which engine a game is made with and which Proton it runs with, and switch to another Proton
- Back up your saves after you play, and [go back](docs/GUIDE.md#your-saves) to earlier ones
- Look for a fix when a game doesn't run right: one change at a time, each with undo. For videos, the order follows what players report on [ProtonDB](https://www.protondb.com) about games with the same engine
- Install Microsoft's video files for one game with [Protontricks](https://github.com/Matoking/protontricks), when no Proton version plays its videos
- Start a game as on a Japanese computer, with the Japanese language and time
- Work with a controller, in Game Mode and on the desktop
- Change how any of your visual novels looks in Steam, with pictures from SteamGridDB
- Find visual novels that are not from Steam in your own folders, and add them to your Steam library. Save the folders you use often to have them at hand
- Mark a game from another shop as needing no patch, when it is the full version already
- Keep a game from another shop out of your Steam library, and still play it from Furokuya
- Add, rename, hide and remove those games and change artwork while Steam runs, if you [allow it](docs/GUIDE.md#changing-steam-while-it-runs)
- Download [LunaTranslator](https://github.com/HIllya51/LunaTranslator) if you want it, and start it together with a game

## The small print

*Furoku* are the little extras that come with Japanese magazines, and *ya* means shop. This one sells nothing: patches are the extras, and Furokuya puts them in for you.

[User guide](docs/GUIDE.md) &nbsp; [Writing a patch.json](docs/PATCH_JSON.md) &nbsp; [Command line](docs/COMMANDS.md) &nbsp; [Development](docs/DEVELOPMENT.md) &nbsp; [Contributing](CONTRIBUTING.md) &nbsp; [Changelog](CHANGELOG.md)

[GNU General Public License, version 3](LICENSE), and [the licenses of the fonts and other parts](docs/GUIDE.md#licenses)
