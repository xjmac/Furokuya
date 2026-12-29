# patch.json

Furokuya recognises most patches by their name. Put a `patch.json` into the folder of a
patch when it does not, when the files have to go somewhere special, or when a patch
needs several steps. A `patch.json` always wins over what Furokuya would guess, and the
folders below it are not searched for other patches.

```json
{
  "steam_app_id": 900001,
  "game_name": "Sample VN",
  "actions": [
    { "type": "extract_archive", "source": "Sample VN Patch.zip", "destination": "{game_dir}/" },
    { "type": "copy_file", "source": "extra/adult.rpa", "destination": "{game_dir}/game/" }
  ]
}
```

## Keys

| Key | Needed | Meaning |
|---|---|---|
| `steam_app_id` | yes | The Steam app id of the game, as a number or as text. |
| `game_name` | no | The name of the game, shown when nothing better is known. |
| `title` | no | Must be text. It is not used. |
| `actions` | yes | The steps, in `[ ]`. They run in this order. |

Furokuya ignores other keys. The file is at most 1 MB, in UTF-8 or in UTF-16 with a byte
order mark. The name may be in capitals, such as `Patch.JSON`. When two folders have a
`patch.json` for the same game, the first one counts, in the order of the folder names.

## Steps

Every step has a `type` and a `source`:

- `source` is a file or folder in the folder of the `patch.json`. It cannot lead out of
  that folder.
- `destination` is a folder of the game. `{game_dir}` stands for the game's folder, and
  without a `destination` the files go there. `{game_dir}/game/` and `game/` mean the
  same. It cannot lead out of the game's folder.
- Folders are separated by `/`. A `\` works too, but JSON needs it twice: `game\\movie`.
- Capitals do not matter: `Data.xp3` finds and replaces `data.xp3`.

### `copy_file`

Copies a file, or everything in a folder. `"source": "."` is the whole folder of the
patch.

```json
{ "type": "copy_file", "source": "adult.xp3", "destination": "{game_dir}/" }
```

With a `/` at the end, or when the game has a folder of that name, `destination` is the
folder the file goes into. Otherwise it is the new name of the file:

```json
{ "type": "copy_file", "source": "adult.xp3", "destination": "{game_dir}/patch2.xp3" }
```

### `extract_archive`

Unpacks an archive into `destination`: `.zip`, `.7z`, `.rar` and `.tar` (also `.tar.gz`,
`.tgz`, `.tar.bz2`, `.tbz2`, `.tar.xz` and `.txz`). Of a `.rar` in pieces, name the first
one. An archive with a password or with links in it is refused.

```json
{ "type": "extract_archive", "source": "Sample VN Patch.zip", "destination": "{game_dir}/" }
```

### `extract_inno_setup`

Unpacks an installer made with Inno Setup (up to 6.2) without running it. When it has
an `app` folder inside, only that one is copied. Try this first for a `setup.exe`: it is
faster than running it, and it changes nothing outside the game. The program for it,
[innoextract](INNOEXTRACT.md), is downloaded the first time.

```json
{ "type": "extract_inno_setup", "source": "setup.exe", "destination": "{game_dir}/" }
```

### `run_proton_executable`

Runs a Windows installer with the Proton build and in the prefix of the game, for 15
minutes at most. `args` is a list of texts, one for each argument. A `destination` has no
effect here: tell the installer in `args` where the game is.

```json
{
  "type": "run_proton_executable",
  "source": "setup.exe",
  "args": ["/VERYSILENT", "/SUPPRESSMSGBOXES", "/DIR={game_dir_win}"]
}
```

| In `args` | Becomes |
|---|---|
| `{game_dir_win}` | The game's folder as Windows sees it, such as `Z:\games\Sample VN`. |
| `{game_dir}` | The game's folder as Linux sees it, such as `/games/Sample VN`. |

Write `/DIR={game_dir_win}` as it is, **without quotes of your own** around the folder,
also when its name has spaces. Quotes would become part of the path, and the installer
could not find the game.

The folder is a working copy beside the game. It takes the place of the game only after
every step worked, so do not write the real path of the game into `args`. What an
installer changes outside that folder, such as the registry, stays.

## Mistakes

Furokuya names a `patch.json` with a mistake and says what is wrong: in the window, in
`--list` and in `get_status` of the daemon. The other patches are found all the same.

- **The game is not clear:** the file is not valid JSON, is too large, or has no usable
  `steam_app_id`. Furokuya treats the folder as if there were no `patch.json`, and may still
  recognise the patch by its name.
- **The game is clear, but something else has the wrong type:** `actions` is not a list,
  a step is not an object, `source` is a number, `args` is not a list of texts. The
  folder is not used at all. Furokuya does not make up other steps.
- **Only seen when the patch is applied:** there are no steps, a `type` is not one of the
  four above, a `source` is missing or brings no files, or a path leads out of its
  folder. The patch fails with a message, and the game stays as it was.
