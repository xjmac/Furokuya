# Furokuya IPC contract

`furokuya --daemon` (also `--service`) serves JSON-RPC 2.0 on a UNIX socket for the
Quick Access plugin and other headless clients. The desktop window calls
`FurokuyaService` in-process and is not a socket client.

The Quick Access plugin lives in the standalone local project `decky-vnpm`. It
is not published as a GitHub repository. This document is the wire contract that
plugin speaks.

## Socket

The daemon and every client pick the path with the same rule
(`ipc_service.default_socket_path`), checked in this order:

1. **Plugin backend running as another user.** When `DECKY_USER_HOME` is set
   and that home belongs to a different user than the caller (Decky runs plugin
   backends as root), the socket is in that user's runtime directory,
   `/run/user/<uid of DECKY_USER_HOME>/furokuya/furokuya.sock`, if that
   directory exists and belongs to the user. Otherwise it is the fallback
   `$DECKY_USER_HOME/.cache/furokuya/furokuya.sock`.
2. **Everyone else** (the daemon itself, a plugin running as the user, the CLI):
   `$XDG_RUNTIME_DIR/furokuya/furokuya.sock` when `XDG_RUNTIME_DIR` is an
   absolute directory owned by the current user; else
   `/run/user/<uid>/furokuya/furokuya.sock` the same way (a daemon started
   from a shell without `XDG_RUNTIME_DIR`).
3. **No runtime directory:** `~/.cache/furokuya/furokuya.sock`.

The systemd user unit always has `XDG_RUNTIME_DIR=/run/user/<uid>`, so on a
Deck both sides end up at `/run/user/1000/furokuya/furokuya.sock` (uid 1000
being the `deck` user). A plugin that cannot import Furokuya must apply the same
rule; trying the rule-1 path and then the `$DECKY_USER_HOME/.cache` fallback is
enough on a Deck.

- Directory mode `0700`
- Socket mode `0600`. If chmod fails, the server logs the failure and keeps
  listening.

## Framing

One JSON-RPC 2.0 request line, one response line. `FurokuyaClient.call` uses a 30
second socket timeout. Long work returns a job ticket immediately; clients poll
`get_job` and do not call `wait_job`.

Limits (the server closes the connection after the error line):

- A request line longer than 1 MiB gets error `-32600` ("request too large").
- A line that is not JSON gets `-32700`; valid JSON that is not an object gets
  `-32600` and the connection stays open.
- `params` may be left out or `null`; anything else but an object gets `-32602`.
- A connection with no request for 60 seconds is closed.
- At most 16 connections at a time; the next one gets error `-32000`
  "too many clients connected; try again later". Retry later.

### Errors

An error answers the request in place of a result:
`{ "jsonrpc": "2.0", "id": 1, "error": { "code": -32602, "message": "..." } }`. The
`id` is `null` when the request could not be read. Nothing was started or stored.

| `code` | Meaning |
|---|---|
| `-32700` | The line is not JSON. |
| `-32600` | Not a request: no object, `method` is missing or not a string, or the line is too long. |
| `-32601` | There is no such method. An older daemon answers this to a method it does not know. |
| `-32602` | A parameter is missing or has the wrong type. |
| `-32000` | Everything else; `message` says what. For example `server is stopping`, `job queue is full`, "too many clients connected; try again later", or a patch that is not in the list any more. |

`-32602` is newer than the rest. What it covers used to be accepted:

- `params` that are neither an object nor `null` counted as empty.
- `app_id` must be a string that is not empty. A whole number is still taken; objects,
  lists, `true` and fractions are not, and neither is a missing one.
- `job_id` must be a string. A missing, `null` or empty one still gives `missing`.
- `choose_patch_game` needs `patch`, and `app_id` has to be there, also when it is `null`.
- `steam_launch_options_compute` needs `wrapper_path`, `current` as a string (`""` when
  the game has no options) and `enabled` as `true` or `false`. A missing `current`
  counted as `""`, and the answer would have erased the user's options.
- `steam_client_hello`: `capabilities` must be a list of strings, and `plugin_version` a
  string, `null` or left out.
- `steam_change_done`: `change_id` must be a string, and `error` a string, `null` or left
  out. Any `ok` but `true` still counts as `false`.
- `steam_failures_dismiss`: `ids` must be a list of strings.

Parameters a method does not know are ignored.

### One daemon

Only one daemon runs per socket. It holds a lock on `furokuya.sock.lock` beside the
socket from its start until the socket is gone. A second `furokuya --daemon` finds the
lock taken, or an older version answering on the socket, says so and exits with
code 10. A socket file left by a crashed daemon is replaced. The lock file stays;
do not delete it. A daemon deletes only the socket it made itself.

## Immediate methods

### `get_status`

No params. Result:

```json
{
  "status": "running",
  "app_name": "Furokuya",
  "version": "0.2.0",
  "mode": "local",
  "local_path": "/home/deck/patches",
  "steam_root": "/home/deck/.local/share/Steam",
  "config_warning": null,
  "patch_source": {
    "state": "complete",
    "reason": "",
    "message": "",
    "folder": "/home/deck/patches",
    "warnings": []
  }
}
```

`patch_source` says how the last scan of the patch folder or share ended:

| `state` | Meaning |
|---|---|
| `not_scanned` | No scan since the daemon started. |
| `not_configured` | No patch folder, or no SMB server and share, is set. |
| `complete` | Everything was read. With `reason` `no_patches` nothing was found; also when a card is missing but its empty folder is still there. |
| `partial` | Some folders were not read. The patches known from them are kept. |
| `failed` | Nothing was read. The patches of the last scan of the same folder are kept. |

`message` is a sentence for the user, or `""`. `reason` is for programs: for
`failed` it is `folder_missing`, `not_a_folder`, `not_readable`,
`server_unreachable`, `server_not_answering`, `connection_lost`,
`connection_failed`, `share_missing`, `login_refused`, `login_busy`,
`username_missing`, `smb_support_missing` or `error`; for `partial` it is
`not_readable` or `limit`. Treat an unknown one like `error`. `warnings` lists
what the user can put right in the patch folder, such as a `patch.json` with a
mistake; it can be there in every state.

`busy: true` is added only while a job that ran past its time limit is still
working; new jobs end as `install_busy` until it finishes.

`version` starts with three numbers. An installed copy may add where it came
from: `0.2.0+g1234567` (a download of that commit), `+modified` (the source had
changed files). Compare only the numbers.

`status` is `"running"` for a live daemon. `mode` and `local_path` come from
`~/.config/furokuya/config.json`.

`config_warning` is `null`, or a message to show the user when the settings
file was damaged or unreadable. A damaged `config.json` is moved aside to
`config.json.corrupt-<time>`, and the last good backup, or else the settings the
daemon had read before, are put in its place. The message says which. When there is
neither, default settings are in use, and background saves are refused until the
user saves Settings in the window. The message stays in every `get_status` until a
client calls `dismiss_config_warning`; its text changes when settings can be read
again. The window and the daemon each show it: a small file beside the settings,
`config.json.recovery`, tells the one that starts later.

### `dismiss_config_warning`

No params. Clears `config_warning` after the client has shown it. Result:
`{ "dismissed": true }` (`false` when there was nothing to clear). When settings were
put back, no other Furokuya process shows the message after that. While there are only
default settings, the window still shows it.

### `choose_patch_game`

Params: `{ "patch": "<patch>", "app_id": "<steam app id>" }`. Stores which game a
patch is for (see "Patches that fit several games"). `patch` and `app_id` come from
a `patch_questions` entry; `app_id` `null` means none of its candidates. Result:
`{ "patch": ..., "app_id": ..., "saved": true }`. With `saved` false the answer
counts only until the daemon stops, because the settings could not be written. The
answer is used at once; `scan_games` again to refresh a list. A patch that is not
in the last scan, or a game that is no candidate, is an error.

### `get_job`

Params: `{ "job_id": "<id>" }`. Result:

```json
{
  "job_id": "<id>",
  "method": "apply_patch",
  "app_id": "900001",
  "status": "running",
  "result": null,
  "error": null,
  "logs": [],
  "queued_at": 1700000000.25,
  "started_at": 1700000003.5,
  "finished_at": null
}
```

`app_id` is `null` for a job that is not about one game. The three times are Unix
times: seconds since 1970 in UTC, with fractions, by the clock of the computer. That
clock can be set while a job runs, so do not take a difference for exact. A time is
`null` until it happened; a job that was cancelled in the queue has no `started_at`.
A job that ran past its time limit has the time of the timeout as `finished_at`.

`status` is one of `queued`, `running`, `succeeded`, `failed`, `cancelled`, or
`missing`. Unknown or empty ids return `{ "job_id": ..., "status": "missing" }`.

A finished `scan_games` job also has `patch_source`, the same object as in
`get_status`. It stands beside `result`, which is the map of games. Check it: when
the share is down the scan still succeeds, with the patches known from before.

A service dict with `success: false` is still job status `succeeded`. An
escaped exception is `failed`, and so is a job that ran past its time limit
(`error` "timed out after N seconds").

### `list_jobs`

No params. Returns the public job records, newest first.

### `cancel_job`

Params: `{ "job_id": "<id>" }`. Results:

- queued job: `{ "job_id", "status": "cancelled" }`; it never runs.
- running job: `{ "job_id", "status": "running", "cancel_requested": true }`.
  A job that has not begun to change its game ends as `cancelled` with result
  `error_code` `"cancelled"`: while it reads the patch folder (it notices when that
  is done), while it waits for another action on the same game, and right before it
  starts. Once the change has begun, the job runs to the end. `scan_games` and
  `steam_changes_apply` change no game and always run to the end.
- finished job: `{ "job_id", "status": <its status> }`; unknown id: `missing`.

### `stop`

No params. Result: `{ "status": "stopping" }`. New jobs are refused at once
(`server is stopping`), and queued jobs and a running one that has not begun to
change its game become `cancelled`. The socket stays up,
so clients can still poll `get_job`, until the running job finishes or reaches
its time limit, and 3 seconds more after a job that finished, so its result can be
read. Then the socket is removed and the daemon exits. With no running job it goes
at once.

SIGTERM, SIGINT and SIGHUP do the same, so `systemctl stop`, a Decky plugin stop,
Ctrl-C or a closed terminal never cuts a running apply or restore short. Under
`nohup` SIGHUP stays ignored. For a daemon that is stuck, a SIGINT (Ctrl-C) at least a
second after the first signal ends it at once and cuts the job off; the game is put
right at the next scan or action. SIGTERM and SIGHUP never do that, however often
they come. With the user unit: `systemctl --user kill -s INT furokuya.service`.

A service manager that kills after a stop timeout must allow for the longest job plus the stop grace (see "Time
limits"): at least 4 hours 30 seconds. The installed user unit uses
`TimeoutStopSec=14490` (4 h 1.5 min). A plugin that stops the daemon must wait
for the socket to disappear for at least as long before it gives up.

## Job methods

These enqueue work and return `{ "job_id", "method", "status": "queued" }`
without waiting:

| Method | Params |
|---|---|
| `scan_games` | none |
| `apply_patch` | `{ "app_id": "<steam app id>" }`, optional `"backup": "none"`, `"light"` or `"full"`, `"ignore_space": true`, `"ignore_update": true` |
| `restore_backup` | `{ "app_id": "<steam app id>" }`, optional `"allow_build_mismatch": true`, `"ignore_space": true`, `"ignore_update": true` |
| `restore_via_steam` | `{ "app_id": "<steam app id>" }`, optional `"ignore_space": true` |
| `fix_codecs` | `{ "app_id": "<steam app id>" }` |
| `steam_changes_apply` | none (see "Steam changes") |

### Results

The `result` of the four jobs that work on one game has:

| Field | Meaning |
|---|---|
| `success` | `true` or `false`. |
| `logs` | The lines of the job, also in the job record while it runs. |
| `error` | Why it failed, for the user. With `success: true` it is missing or `null`. |
| `error_code` | For programs, see the table. It is missing when there is no code for the reason. |
| `notes` | Sentences the user has to see, also after a success (see below). Only when there are any. |
| `warning`, `warning_code`, `warning_message` | Something the user has to know about a restore. Only then. |
| `actions` | Calls to offer to the user. Only then. |
| `message` | Only `fix_codecs`: what was done, or why it did not work (`error` is the same text then). Missing when it was refused before it began. |
| `validate_started` | Only `restore_via_steam`. |

| `error_code` | Jobs | Extra fields |
|---|---|---|
| `game_not_installed` | all four | |
| `game_not_listed` | `apply_patch`, `fix_codecs` | |
| `patch_ambiguous` | `apply_patch` | `patch_questions` |
| `patch_source_unavailable` | `apply_patch` | |
| `game_folder_unconfirmed`, `game_folder_refused` | `apply_patch`, `restore_backup` | `folder` |
| `game_running` | all but `fix_codecs` | `programs` |
| `steam_updating` | all but `fix_codecs` | |
| `steam_update_unfinished` | `apply_patch`, `restore_backup` | `actions` |
| `not_enough_space` | all but `fix_codecs` | `drives`, `actions` |
| `backup_choice_needed` | `apply_patch` | `is_non_steam`, `backup_size`, `free`, `actions` |
| `backup_damaged`, `backup_unreadable` | `apply_patch`, `restore_backup` | |
| `backup_build_mismatch` | `restore_backup` | `backup_build`, `installed_build`, `actions` |
| `not_a_steam_game` | `restore_via_steam` | |
| `install_busy` | every job | |
| `cancelled` | all four; the job status is `cancelled`, too | |

`warning_code` is `backup_not_original` (`restore_backup`) or
`steam_restore_leftovers` (`restore_via_steam`). Show `error` for a code you do not
know.

The result of `scan_games` is a map from `app_id` to the game:

```json
{
  "900001": {
    "app_id": "900001",
    "name": "Sample VN",
    "is_non_steam": false,
    "is_installed": true,
    "path": "/home/deck/.local/share/Steam/steamapps/common/SampleVN",
    "library_path": "/home/deck/.local/share/Steam",
    "has_local_patch": true,
    "has_vndb_18_patch": true,
    "is_patched": false,
    "has_backup": false,
    "has_clean_backup": false,
    "vndb_rating": 8.5,
    "developer": "Sample Studio",
    "released": "2020-01-31"
  }
}
```

It holds the visual novels VNDB knows on Steam, installed or not, and every installed
game that Furokuya patched or has a backup of. Such a game stays in the list when VNDB
no longer has it, so that it can be restored. `has_vndb_18_patch` says whether VNDB
lists an English 18+ patch for the game; many have none.
`has_local_patch` says that the patch folder has a patch for the game. `path` and
`library_path` can be `""` for a game that is not installed. `vndb_rating` (0 to 10),
`developer` and `released` can be `null`. The last two are known only once the game's
page was opened in the window, which asks VNDB for them; a scan does not. `released`
is `YYYY-MM-DD`, or only `YYYY-MM` or `YYYY`. `has_clean_backup` is a backup of the
original game; `has_backup` alone may hold patched files. `backup_unreadable`,
`patch_questions` and `no_patch_needed` are there only when they apply. With
`no_patch_needed` the user marked a non-Steam game as needing no patch, and `is_patched`
is `true` as well. A game's DLC, such as the later
seasons of a novel, has no entry of its own while the game is in the list:
`installed_addons` then has the app ids of the DLC that is installed, and `addons` what
they are called beside the title, such as `"Season 2"`. Both are missing when there
is none. A scan sees what the window learned
from VNDB since; the daemon itself never asks VNDB.

The daemon asks no questions: `restore_via_steam` starts at once (it purges
the patch files and starts a Steam validate), and `fix_codecs` has no confirm
either. A client such as the Decky plugin must ask the user to confirm before
it sends `restore_via_steam` or `fix_codecs`, and the same goes for
`restore_backup` with `allow_build_mismatch` and for every `ignore_space` and
`ignore_update`. Do not expect a confirm inside the daemon. These parameters
count only when they are really `true`.

`apply_patch` saves the backup the user wants: `none`, `light` (only the original
files the patch replaces) or `full` (a copy of the game). The settings say so for each
kind of game (`full_backup_steam` and `full_backup_non_steam` in `config.json`: `ask`
or one of the three; the older `always` is `full` and `never` is `none`). With `ask`,
the job changes nothing and answers `"error_code": "backup_choice_needed"`, unless
the game has a backup that is used again or a patch of Furokuya in it. `error` is the
question, `backup_size` and `free` are bytes (`free` is missing when the drive does
not tell), and `actions` has the three answers: the same call with `"backup"`
set. The recommended one is `none` for a Steam game, which Steam can repair, and `light`
for any other. `backup` in a call always wins over the settings. Any other value of it
is ignored.

A plugin should call `cancel_job` to cancel a queued or waiting job. It must
handle job status `cancelled` and the error codes `cancelled` and
`install_busy`. A job that is already applying or restoring cannot be
cancelled.

Not implemented in this repository: the Decky plugin is a separate project. It
still has to consume `config_warning`, `dismiss_config_warning`, the restore
warnings (`warning_code`), the `backup_build_mismatch` result with its
`actions`, the error codes `game_running`, `game_folder_unconfirmed`,
`game_folder_refused`, `backup_choice_needed`, `backup_damaged`, `backup_unreadable`,
`not_a_steam_game`, `not_enough_space`, `steam_updating`,
`steam_update_unfinished`, `patch_ambiguous`, `patch_source_unavailable`,
`game_not_installed` and `game_not_listed`, the request error `-32602`, the fields
`patch_source`, `patch_questions`, `backup_unreadable`, `notes`, `app_id`, `queued_at`,
`started_at` and `finished_at`, and `choose_patch_game`.

Send `app_id` as a string. The desktop window may pass a
resolved game or patch record in-process; that is not on the wire.

`app_id` is the key `scan_games` returns for the game. For a non-Steam game that
is the unsigned 32-bit id stored in its shortcut (`appid` in `shortcuts.vdf`),
which is the one Steam uses. Older versions used an id computed from the path and
the title, so do not keep these ids across an update; scan again. The computed id
is used only when the shortcut has none. When two shortcuts have the same stored
id, the second is listed under another free id. Only shortcuts of the Steam
account in use are listed, or those of every account when it is not known which
one that is.

A game whose manifest is there but whose folder is gone has `is_installed: false`.
When the folder is gone because a patch or restore was cut off, `scan_games` puts
it back and the game counts as installed. A scan never waits for another action.

A job for a game that Steam does not have installed answers `"error_code":
"game_not_installed"`. `apply_patch` and `fix_codecs` answer `"game_not_listed"` when
the game is installed but `scan_games` leaves it out, because VNDB does not know it
as a visual novel and Furokuya has not added or changed it.
`restore_backup` and `restore_via_steam` do not look at the list.

`backup_unreadable: true` is added to the entry of a game whose backup cannot be
read right now. `has_backup` and `has_clean_backup` are then false, but that does
not mean that there is none. A damaged backup counts as none.

`fix_codecs` changes the prefix in the Steam library that holds the game. When
only another library has one, that one is changed and `message` says so.

Each backup records the Steam build id of the game it was taken from. If
Steam updated the game since, `restore_backup` changes nothing and its result
has `"success": false`, `"error_code": "backup_build_mismatch"`,
`"backup_build"` and `"installed_build"`. Offer Restore via Steam instead, or
repeat the call with `"allow_build_mismatch": true` only after the user
confirmed restoring the older files. Applying a patch with a full backup in that state takes a
fresh one instead of reusing the old one. When a patch is still in the game,
the old one is moved to `.furokuya-moved-aside`, because the fresh one does not hold
the original game.

A light backup is never restored over a newer build, whatever the call says: its
`actions` have only `restore_via_steam`.

The same result lists the choices in `actions`, so a client does not have to
build them itself. Each one is a ready call plus the question to ask first;
send it only after the user confirmed that question:

```json
{
  "success": false,
  "error_code": "backup_build_mismatch",
  "backup_build": "111",
  "installed_build": "222",
  "actions": [
    { "id": "restore_via_steam", "label": "Restore via Steam",
      "method": "restore_via_steam", "params": { "app_id": "900001" },
      "confirm": "<question>", "recommended": true },
    { "id": "restore_anyway", "label": "Restore the older backup anyway",
      "method": "restore_backup",
      "params": { "app_id": "900001", "allow_build_mismatch": true },
      "confirm": "<question>", "recommended": false }
  ],
  "logs": []
}
```

`apply_patch`, `restore_backup` and `restore_via_steam` change nothing while the
game runs: a running game would keep writing its saves into the old folder. The
result has `"success": false`, `"error_code": "game_running"` and `programs`,
the names of the programs found. A program counts when its working directory,
its executable or a file it has open is inside the game folder, so a terminal
opened in there counts too. The check runs before the work starts and again
right before the changed folder is swapped in. Show `error` and let the user
try again after closing the game.

`apply_patch` and `restore_backup` also change nothing in these cases, and
neither does `restore_via_steam` where it is named. Show `error`:

- `"error_code": "backup_damaged"`: the backup is not complete, so it cannot be
  restored, or a patch is in the game and a new backup would not hold the
  original files. Offer Restore via Steam for a Steam game.
- `"error_code": "backup_unreadable"`: it cannot be told whether there is a
  backup, for example because of a drive error. Let the user try again.
- `"error_code": "steam_updating"` (also `restore_via_steam`): Steam is updating,
  downloading or checking the game right now, or Furokuya asked it to less than two
  minutes ago. Let the user try again when Steam is done.
- `"error_code": "steam_update_unfinished"`: an update was cut off or paused, or
  the game is not fully installed. The user may go on with `ignore_update`.
- `"error_code": "not_enough_space"` (also `restore_via_steam`): a drive is too
  full. `drives` lists each one with `drive` (a name to show), `needed` and `free`
  in bytes. The numbers are an estimate, so the user may go on with
  `ignore_space`.

The last two results have one entry in `actions`, like the ones above: the same
call with the parameter added (and with what was confirmed before), and the
question to ask first. Its `id` is `try_anyway`.

What Steam does is read from the app manifest (`StateFlags`) when the job starts
and again right before the changed folder is swapped in. An update that only
waits, or a manifest that is missing or cannot be read, stops nothing.

`restore_via_steam` for a game that is not from Steam answers `"error_code":
"not_a_steam_game"` and changes nothing, because Steam could not bring the files
back. That comes before any question about its folder (below), because confirming the
folder would not help.

`apply_patch` answers `"success": false`, `"error_code":
"patch_source_unavailable"` when the patch folder or share cannot be read, or the
share goes away while the patch is copied. The game is unchanged. Show `error`; it
says why. "No patch available" means that the folder was read and has none.

#### Patches that fit several games

Furokuya offers a patch only when its name clearly means one game. When several games
are left, `scan_games` adds `patch_questions` to the entry of each of them:

```json
"patch_questions": [
  {
    "patch": "/home/deck/patches/Sample Saga Patch.zip",
    "name": "Sample Saga Patch.zip",
    "candidates": [
      { "app_id": "900001", "name": "Sample Saga Vol. 1" },
      { "app_id": "900002", "name": "Sample Saga Vol. 2" }
    ],
    "answer": null,
    "one_of": 0
  }
]
```

`answer` is `null` while the question is open, the chosen `app_id`, or `""` for
none of them. The key is missing when there is no question. One candidate alone is
possible: the number in the patch's name is then not in the title, or the patch is a
`.part2.rar` (or a later one) without its first piece. `one_of` above 0 is another
reason: so many patches are for this game and its DLC, and Furokuya uses one of them.
Choosing one answers the others with `""`. Ask the user, and
send the answer with `choose_patch_game`. `apply_patch` on a game whose only patch
has an open question changes nothing and answers `"error_code": "patch_ambiguous"`
with the same `patch_questions`.

`apply_patch` with a Windows installer also fails, without an `error_code`, when
other programs still run in the game's Proton prefix; `error` names them.

A result can hold `notes`, a list of sentences the user has to see. Show them
with every result: when the job succeeded, when it failed and when it was refused.
They say for example:

- that files of the user were moved, such as a file they had edited that a
  restore put back to the original. The note names the files and the folder they
  are in now (`.furokuya-moved-aside/<time>` in the game folder).
- that files of an earlier patch stay in the game, because the new one does not
  bring them.
- that an installer changed no file in the game folder.
- that the folder of the patch holds other archives for this game, which were not
  installed.
- that the Proton build picked in Steam is not installed, and which one was used.
- that a full earlier copy of the game was kept after an interrupted change, or
  that an old copy could not be deleted, and where it is.
- that a new backup does not hold the original game, or that a damaged or
  outdated one was moved to `.furokuya-moved-aside`.
- that Steam has an update waiting that can replace files of the patch.

The key is missing when there is nothing to say. The same lines are in `logs`.

For a non-Steam game Steam only knows the executable, so Furokuya takes the folder
around it for the game. `apply_patch` and `restore_backup` refuse such a folder and change
nothing in two cases; both results have `"success": false` and `folder`:

- `"error_code": "game_folder_unconfirmed"`: the user has not confirmed yet that
  the folder holds only this game. The daemon cannot ask. Tell the user to open
  the game in the Furokuya window and apply or restore it there once. The window
  asks, remembers the answer in `config.json` (`confirmed_game_folders`), and
  the daemon accepts the folder from then on.
- `"error_code": "game_folder_refused"`: the folder is shared, for example the
  home folder, a system folder, a whole drive, `Downloads`, `Desktop`, `Games`, a
  Steam library, or a folder that also holds another game in Steam. `error` says
  why. No confirmation changes that; the game has to move into a folder of its
  own.

`restore_backup` can succeed with `"warning": true`, `"warning_code":
"backup_not_original"` and a `warning_message`: the backup is back, but the game
already held patched files when it was made. Do not say that the original game
was restored; offer Restore via Steam for a Steam game.

`restore_via_steam` results carry `validate_started` (bool): Steam validation
was started. With an `error` it is false and nothing was changed. When Steam
could not be opened it is false without an `error`, the patch files are already
gone, and the last line in `logs` tells the user to verify the files in Steam. When it was started but some patch files could not be removed,
the result is `"success": false` with `"warning": true`,
`"warning_code": "steam_restore_leftovers"` and a `warning_message`; the logs
name the leftover files. Show that as a warning (Steam is repairing the game),
not as a failure; the desktop window does the same. Without `warning`, a
`success: false` is a real failure.

### Time limits and the per-game lock

Jobs run one at a time. Each method has a time limit: `scan_games` 15 minutes,
`apply_patch`, `restore_backup` and `restore_via_steam` 4 hours, `fix_codecs`
5 minutes, `steam_changes_apply` 10 minutes. A job past its limit becomes
`failed` (the caller is told of the timeout). The stuck work cannot be killed
and may still finish in the background (a line is added to its logs; the result
is dropped). No further job starts, for any game, until that thread has really
finished: each job that would start meanwhile ends at once with
`"success": false, "error_code": "install_busy"`, and `get_status` adds
`"busy": true`. On `stop` such leftovers get 30 more seconds.

A game is changed by one action at a time (the desktop window and the daemon
share the lock). A job that finds its game busy logs
"Waiting for another Furokuya action on this game to finish...", can be cancelled
while it waits, and gives up after 15 minutes with result
`"success": false, "error_code": "install_busy"`. `fix_codecs` waits 3 minutes for
the game and then at most 1 minute for its Proton prefix, so it gives up before its
time limit.

Waiting jobs are capped at 64. A running job does not take a slot. The next
long call raises `job queue is full` and stores nothing. That message does not
contain `socket` or `connection`. Finished jobs are capped at 64;
the one that ended first leaves first.

## Steam changes (Decky plugin)

Steam keeps `localconfig.vdf`, `shortcuts.vdf` and `config.vdf` in memory and writes them
back when it exits, so Furokuya never writes those files while Steam runs:

- **Desktop Mode:** the window refuses the write and offers
  "Exit Steam and apply" (`steam -shutdown`, wait for Steam to exit, then write).
  `install.sh` prints the same advice and skips its Steam step. `uninstall.sh`
  stops before it deletes anything (in a terminal it waits for Steam to be closed).
  It stops the daemon before it touches Steam's files.
- **Game Mode:** Steam always runs. The change goes into a pending queue
  (`$FUROKUYA_SHARE_DIR/steam-pending.json`, default `~/.local/share/furokuya`). The
  plugin applies it through `SteamClient` when it is connected and said it can.
  Anything else stays *pending until Steam is closed*. The daemon looks every 2
  seconds whether it can be applied, for the first time a minute after
  `furokuya --daemon` started, so a Steam that starts at login is seen. The window
  applies it when it starts, while it is open as soon as Steam is closed, and before any newer change it writes itself.

Every Furokuya process takes one lock before it reads either file and keeps it until
the new file is in place. Right before the rename it checks again that Steam is
closed and that the file is still the one it read. A moment remains between that
check and the rename: if Steam starts or saves exactly then, one of the two
writes is lost. Furokuya cannot lock Steam out.

### Change kinds

Each pending change has `id`, `kind`, `queued_at`, `plugin_failed`, the
`account` and `steam_root` described below, and:

| `kind` | Fields | SteamClient call the plugin makes |
|---|---|---|
| `luna_option` | `app_id`, `enabled`, `is_non_steam`, `wrapper_path` | read the app's current launch options, ask `steam_launch_options_compute`, then `SteamClient.Apps.SetAppLaunchOptions(app_id, launch_options)` |
| `clear_luna` | `wrapper_path` | for every app whose options contain `wrapper_path`: compute with `enabled: false`, then `SetAppLaunchOptions` |
| `add_shortcut` | `game_path`, `app_name`, `replace_same_name`, `replace_exe`, `replace_appid_32`, `novel` | `SteamClient.Apps.AddShortcut(...)` |
| `remove_shortcut` | `app_name`, `appid_32` and/or `exe_path` (at least one) | `SteamClient.Apps.RemoveShortcut(...)` |
| `shortcut_icon` | `appid_32`, `app_name` | `SteamClient.Apps.SetShortcutIcon(appid_32, path)` with the picture in the icon slot of the grid folder |
| `proton_version` | `app_id` (of a shortcut: its own id), `tool` (Steam's name for it, `""`: Steam chooses), `app_name` | `SteamClient.Apps.SpecifyCompatTool(app_id, tool)` |
| `starter_option` | the fields of `luna_option`, and `app_name` | the same as for `luna_option`, and `SetShortcutLaunchOptions` for a shortcut |

`novel` is the visual novel the user chose on VNDB (`vn_id`, `vn_title`, `rating`, `votecount`,
`original_language`, `other_titles`), or `null`. The file writer remembers it for the library; Steam itself has no place for it.

`luna_option` with `enabled: true` is refused when Steam is the Flatpak version
(it cannot see the wrapper) and when LunaTranslator is no longer installed. The
file writer adds it only in the active Steam account's profile; switching it off
and `clear_luna` cover every profile. Removing LunaTranslator drops queued
changes with `enabled: true`.

`account` is the Steam account (its `userdata` folder name) and `steam_root` the
Steam install that were in use when the change was queued. The change waits
until both are in use again. Both are `null` for changes that cover every
profile (`luna_option` with `enabled: false`, `clear_luna`); those never wait
for an account. A change without an account from an older version is applied when
there is only one profile, and otherwise fails instead of going to a guess.

A newer change for the same target (same app for `luna_option`, same
`game_path` for `add_shortcut`, same `appid_32`/`exe_path` for
`remove_shortcut`) replaces the older one of the same account. `enabled: false`
replaces the waiting `enabled: true` of every account. `enabled: true` does not
replace a waiting `enabled: false`, which still counts for the other profiles;
both stay, in order.

Changes are applied oldest first. One leaves the queue only after it worked or
failed for good. When Steam starts in the middle, or another program keeps
changing the file, it stays with everything after it.

Shortcut rules (the same for the file writer and the plugin):

- `add_shortcut` finds its shortcut by the executable (`Exe`): the same path
  first, then a link to the same file, and among equals the one with the title.
  `app_name` alone never decides, and neither does the id.
- `add_shortcut` updates an existing shortcut for the same executable and keeps
  its id (also under a new title), launch options, play time and tags. If only a
  *different* shortcut has the same name, or the id the new one would get, it is
  left alone and the change fails, unless `replace_same_name` is true: the user
  was asked and agreed to replace it. Then `replace_exe` and `replace_appid_32`
  (its `Exe` and stored id, `null` when it had none) say which one the user was
  shown. Only that one may be replaced; when it is not there any more, the change
  fails. The replaced shortcut keeps its id.
  The plugin must not replace such a shortcut on its own; report `ok: false`.
- A change queued by an older version has no `replace_exe`. It is applied without
  replacing anything.
- `remove_shortcut` removes only the shortcut with that `appid_32` (the stored id)
  or `exe_path`. With both, the path decides between shortcuts that share the id.
  When several still match, nothing is removed and the change fails. Another
  shortcut with the same name stays.
- The file writer changes only the active Steam account's profile (the most
  recently logged-in one); other profiles are never touched. With several
  profiles and no recorded login it writes nothing and the change fails.
  `add_shortcut` fills empty art slots of the shortcut from Furokuya's cache and
  keeps the others. `remove_shortcut` deletes its art in every format, except
  art that another shortcut with the same id still uses.
- Furokuya copies `shortcuts.vdf` to `shortcuts.vdf.furokuya-<UTC time>Z.bak` (newest five
  kept) before each write. Older backups have local time and no `Z`.
- A file that Furokuya could not write back without losing something is left alone
  and the change fails.

### Flow

1. `steam_client_hello` with the kinds the plugin can apply. Send it when the
   plugin loads and at least every 120 seconds; after 120 seconds without a hello
   or `steam_changes_list` the plugin counts as disconnected, and the window shows
   new changes as pending until Steam is closed.
2. `steam_changes_list` returns the pending changes of those kinds that the
   plugin has not failed yet and that fit the account in use, oldest first.
   Apply them in that order. A change is held back while an older one for the
   same game or shortcut has to wait for Steam to be closed, because that one
   would undo it later.
3. For each change: apply it through `SteamClient`, then `steam_change_done`.
4. On any error, or when `SteamClient` is missing, report `ok: false`. The
   change stays pending until Steam is closed and is not offered to the plugin again.
   If it then fails for good when applied with Steam closed, it leaves the queue
   and the user repeats the action from Furokuya. A pending `add_shortcut` that meets
   a same-name shortcut is handled the same way.
5. Such a failure is kept as a notice under `failed` in `steam_changes_status`,
   whoever applied the change, until someone has shown it. The window shows it in
   a dialog and dismisses it. A plugin that shows it calls
   `steam_failures_dismiss` with its `id`. The newest 20 are kept.

The Game Mode `SteamClient` write path lives in the plugin (separate
`decky-vnpm` project) and is not implemented in this repository; this section
is the whole contract.

### `steam_client_hello` (immediate)

Params: `{ "capabilities": ["luna_option", "remove_shortcut"], "plugin_version": "1.0.0" }`.
`capabilities` must be a list; unknown kinds are dropped. Result:
`{ "protocol": 1, "accepted": ["luna_option", "remove_shortcut"], "pending": 2 }`.

### `steam_changes_list` (immediate)

No params. Result: `{ "changes": [ { "id": "<id>", "kind": "luna_option", "account": "<account id>", "steam_root": "<path>", ... } ], "label": "pending until Steam is closed" }`.

### `steam_launch_options_compute` (immediate)

Params: `{ "current": "<options now>", "wrapper_path": "<path>", "enabled": true }`.
Result: `{ "launch_options": "<options to set>" }`. This is the same insert or
strip Furokuya uses for the files, so both routes produce the same text.

- With `enabled: true` the call fails with an error message on Flatpak Steam,
  when LunaTranslator is not installed, or when the wrapper cannot be written.
  Set nothing and report `ok: false` with that message.
- With `enabled: false` the text comes back unchanged when the wrapper is used
  in a way Furokuya does not edit (for example `bash "<wrapper>" %command%`). The
  game still starts, because a working file stays at the wrapper's path.

### `steam_change_done` (immediate)

Params: `{ "change_id": "<id>", "ok": true }` or
`{ "change_id": "<id>", "ok": false, "error": "<why>" }`. Result:
`{ "id": "<id>", "status": "applied" }` (removed from the queue),
`{ ..., "status": "pending", "label": "pending until Steam is closed" }` (failed,
kept for the Steam-closed path), or `{ ..., "status": "missing" }`.

### `steam_changes_status` (immediate)

No params. Result: `{ "steam_running": bool, "plugin_capabilities": [...], "label": "...", "changes": [ { ..., "description": "...", "waiting_for": null } ], "failed": [ { "id": "<id>", "change": "...", "error": "...", "failed_at": 1700000000.0 } ] }`.
`changes` holds every waiting change, also those of another account; for these
`waiting_for` says in a sentence what they wait for.

### `steam_failures_dismiss` (immediate)

Params: `{ "ids": ["<id from failed>"] }`. Forgets these failures once the user
has seen them. Result: `{ "dismissed": 1 }`; unknown ids are ignored.

### `steam_changes_apply` (job)

No params. Returns a job ticket. The job result is
`{ "applied": [...], "failed": [...], "waiting": [...], "pending": n, "steam_running": bool, "busy": bool }`.
`waiting` lists changes that were left in the queue, each with `id`, `change` and
`reason`. While Steam runs nothing is applied (`steam_running: true`). `busy`
means another Furokuya process is applying the queue. The daemon also queues this job
itself when Steam is closed and a change can be applied (see above); a try of its
own that changed nothing does not stay in `list_jobs`.

## Start

`install.sh` installs and enables a systemd **user** unit,
`~/.config/systemd/user/furokuya.service`, that runs
`~/.local/share/furokuya/bin/furokuya --daemon` with the user session:

- `Restart=on-failure` (`RestartSec=10`); a clean stop is not restarted.
- `KillMode=mixed`: SIGTERM goes to the daemon only, which then lets the
  running job finish; a patch installer it waits for is not signalled.
- `TimeoutStopSec=14490`: the longest job limit (4 hours) plus the 30 second
  stop grace, with a minute to spare. It is a fixed number; a test keeps it in
step with the job limits, and it must be raised if a job limit is raised.

```bash
systemctl --user status furokuya.service
systemctl --user restart furokuya.service
```

The unit's output is in the journal: `journalctl --user -u furokuya`. A daemon started
by hand without a terminal writes to `~/.local/share/furokuya/furokuya.log`.

`install.sh` stops the daemon before it puts a new version in place, waits for
its running job, and starts it again. The socket is gone meanwhile.

When the Python environment of an installed copy is damaged and cannot be
repaired (offline), there is no socket either. The unit then stays active and the
launcher tries again by itself, after 10 seconds, then 20, up to every 10
minutes. The unit sets `FUROKUYA_SERVICE=1` for this. Each try is in the journal.

`uninstall.sh` stops and disables the unit (waiting for a running job) and
removes the file. The Decky plugin should not start its own daemon; if the
socket is missing it can ask the user to run
`systemctl --user enable --now furokuya.service`.

By hand:

```bash
furokuya --daemon
```

`--service` is the same flag. The installed launcher is
`~/.local/share/furokuya/bin/furokuya`.

| Exit code | Meaning |
|---|---|
| `0` | Stopped by `stop` or a signal. |
| `1` | A crash, with its traceback in the output, or the launcher could not prepare the Python environment. |
| `2` | A mistyped option. |
| `10` | Another daemon is already running, or still finishing its last job. |
| `11` | Started as root. |
| `12` | The socket or a folder Furokuya needs cannot be made, for example because the home folder is missing or not writable. |
| `13` | The socket stopped working. The running job was finished first. |

Before, `1` also meant "already running" and `2` also "started as root". The user
unit starts the daemon again 10 seconds after every code but `0`, so one that found
another still finishing takes over once that has ended.

The daemon refuses to run as root (effective uid 0): it would read root's
settings, put its socket under root's directories where the plugin does not
look, and leave root-owned files in game folders that Steam cannot update.
It logs why and exits with code `11` before reading any settings or creating
the socket. A Decky backend running as root must not spawn it; the user unit
starts it as the desktop user.

Network shares: the daemon reuses one SMB connection pool. When the last SMB
call failed, or the share was not used for 5 minutes (time asleep counts), the
pool is dropped and a fresh connection is opened before the next scan or
apply, so a Deck that slept or changed networks does not keep failing on a dead
connection. A reset is skipped while another transfer still uses the pool.
