<h1><img src="docs/pictures/scene-title.jpg" alt="Furokuya, free visual novel patch manager. Furoko: Welcome! You bring the patch, I put it in. What do you need?"></h1>

<p align="center">
  <a href="#install-furokuya"><img src="docs/pictures/choice-install.png" width="440" alt="Install Furokuya"></a><br>
  <a href="#patch-a-game"><img src="docs/pictures/choice-patch.png" width="440" alt="Patch a game"></a><br>
  <a href="#something-went-wrong"><img src="docs/pictures/choice-wrong.png" width="440" alt="Something went wrong"></a><br>
  <a href="#what-else-can-you-do"><img src="docs/pictures/choice-more.png" width="440" alt="What else can you do?"></a>
</p>

Furokuya (付録屋) installs patches for the visual novels on your Linux PC or Steam Deck. It is free, and it does not sell, host or include games or patches.

Furokuya is made with AI assistance, both the code and the pictures of Furoko.

## Install Furokuya

![Furoko: One line in a terminal and I am in your Steam library.](docs/pictures/scene-install.jpg)

Close Steam. On a Steam Deck, switch to Desktop Mode. Then run this in a terminal:

```bash
curl -sSL https://raw.githubusercontent.com/xjmac/Furokuya/main/install.sh | bash
```

It needs no root access. Run the same line again to update. The guide has [more about the installer](docs/GUIDE.md#install-and-update) and [how to uninstall](docs/GUIDE.md#uninstall).

## Patch a game

![Furoko: Pick a game, press Apply patch. That is all you do.](docs/pictures/scene-patch.jpg)

1. Put your patches in one folder, or on a network share, and choose it in Furokuya.
2. Pick a game that says **Ready to patch**.
3. Press **Apply patch**. The first time, this also saves a full backup of the game, so it needs the space for a copy.

![Furokuya's library, with a game that is ready to patch](docs/pictures/library.jpg)

## Something went wrong

![Furoko: Don't worry! I kept a copy of your original game.](docs/pictures/scene-wrong.jpg)

| What happened | What to do |
|---|---|
| The patch failed | The page says why. **Try again** once that is fixed |
| The game does not work with the patch | Open the game and press **Restore backup**. Your saves stay |
| The backup is missing or damaged | Press **Restore via Steam** to repair the game (Steam games only) |
| Videos do not play | Press **Fix video** |
| A game is not listed | Furokuya lists every game in your Steam library that has a page on [VNDB](https://vndb.org). Add others with **Add a game** |

## What else can you do?

![Furoko: What else can I do? Let me think…](docs/pictures/scene-more.jpg)

- Unpack zip, rar, 7z and tar patches, and run Windows installers with the game's own Proton
- Work with a controller, in Game Mode and on the desktop
- Find covers and backgrounds, and use them in Steam
- Download [LunaTranslator](https://github.com/HIllya51/LunaTranslator) if you want it, and start it together with a game

## The small print

[User guide](docs/GUIDE.md) &nbsp; [Writing a patch.json](docs/PATCH_JSON.md) &nbsp; [Command line](docs/COMMANDS.md) &nbsp; [Development](docs/DEVELOPMENT.md) &nbsp; [Contributing](CONTRIBUTING.md) &nbsp; [Changelog](CHANGELOG.md)

[MIT License](LICENSE), and [the licenses of the fonts and LunaTranslator](docs/GUIDE.md#licenses)
