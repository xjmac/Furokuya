# VNPM IPC contract

`vnpm --daemon` (also `--service`) serves JSON-RPC 2.0 on a UNIX socket for the
Quick Access plugin and other headless clients. The desktop window calls
`VNPMService` in-process and is not a socket client.

The Quick Access plugin lives in the standalone local project `decky-vnpm`. It
is not published as a GitHub repository. This document is the wire contract that
plugin speaks.

## Socket

- Path: `~/.cache/vnpatchmanager/vnpm.sock`
- On Steam Deck, when Decky sets `DECKY_USER_HOME`, the plugin uses
  `$DECKY_USER_HOME/.cache/vnpatchmanager/vnpm.sock`
- Directory mode `0700`
- Socket mode `0600`. If chmod fails, the server logs the failure and keeps
  listening.

## Framing

One JSON-RPC 2.0 request line, one response line. `VNPMClient.call` uses a 30
second socket timeout. Long work returns a job ticket immediately; clients poll
`get_job` and do not call `wait_job`.

Limits (the server closes the connection after the error line):

- A request line longer than 1 MiB gets error `-32600` ("request too large").
- A line that is not JSON gets `-32700`; valid JSON that is not an object gets
  `-32600` and the connection stays open.
- A connection with no request for 60 seconds is closed.
- At most 16 connections at a time; the next one gets error `-32000`
  "too many clients connected; try again later". Retry later.

Only one daemon runs per socket. A second `vnpm --daemon` finds the live
socket, logs "Another VNPM daemon is already listening" and exits with code 1.
A socket file left by a crashed daemon is replaced.

## Immediate methods

### `get_status`

No params. Result:

```json
{
  "status": "running",
  "app_name": "VN Patch Manager",
  "version": "0.2.0",
  "mode": "local",
  "local_path": "/home/deck/patches",
  "steam_root": "/home/deck/.local/share/Steam"
}
```

`status` is `"running"` for a live daemon. `mode` and `local_path` come from
`~/.config/vnpatchmanager/config.json`.

### `get_job`

Params: `{ "job_id": "<id>" }`. Result:

```json
{
  "job_id": "<id>",
  "method": "apply_patch",
  "status": "queued",
  "result": null,
  "error": null,
  "logs": []
}
```

`status` is one of `queued`, `running`, `succeeded`, `failed`, `cancelled`, or
`missing`. Unknown or empty ids return `{ "job_id": ..., "status": "missing" }`.

A service dict with `success: false` is still job status `succeeded`. An
escaped exception is `failed`, and so is a job that ran past its time limit
(`error` "timed out after N seconds").

### `list_jobs`

No params. Returns the public job records, newest first.

### `cancel_job`

Params: `{ "job_id": "<id>" }`. Results:

- queued job: `{ "job_id", "status": "cancelled" }`; it never runs.
- running job: `{ "job_id", "status": "running", "cancel_requested": true }`.
  The job gives up only while it is still waiting for another action on the
  same game; it then ends as `cancelled` with result `error_code`
  `"cancelled"`. Once the engine has started, the job runs to the end.
- finished job: `{ "job_id", "status": <its status> }`; unknown id: `missing`.

### `stop`

No params. Result: `{ "status": "stopping" }`. New jobs are refused at once
(`server is stopping`) and queued jobs become `cancelled`. The socket stays up,
so clients can still poll `get_job`, until the running job finishes or reaches
its time limit; then the socket is removed and the daemon exits. SIGTERM and
SIGINT do the same, so `systemctl stop` or a Decky plugin stop never cuts a
running apply or restore short. A service manager that kills after a stop
timeout should allow for the longest job (see "Time limits").

## Job methods

These enqueue work and return `{ "job_id", "method", "status": "queued" }`
without waiting:

| Method | Params |
|---|---|
| `scan_games` | none |
| `apply_patch` | `{ "app_id": "<steam app id>" }` |
| `restore_backup` | `{ "app_id": "<steam app id>" }`, optional `"allow_build_mismatch": true` |
| `restore_via_steam` | `{ "app_id": "<steam app id>" }` |
| `fix_codecs` | `{ "app_id": "<steam app id>" }` |
| `steam_changes_apply` | none (see "Steam changes") |

The daemon asks no questions: `restore_via_steam` starts at once (it purges
the patch files and starts a Steam validate). A client such as the Decky
plugin must ask the user to confirm before it sends `restore_via_steam`,
and the same goes for `restore_backup` with `allow_build_mismatch`.

IPC callers pass `app_id` as a string. The desktop window may pass a
resolved game or patch record in-process; that is not on the wire.

Each backup records the Steam build id of the game it was taken from. If
Steam updated the game since, `restore_backup` changes nothing and its result
has `"success": false`, `"error_code": "backup_build_mismatch"`,
`"backup_build"` and `"installed_build"`. Offer Restore via Steam instead, or
repeat the call with `"allow_build_mismatch": true` only after the user
confirmed restoring the older files. Applying a patch in that state takes a
fresh backup instead of reusing the old one.

### Time limits and the per-game lock

Jobs run one at a time. Each method has a time limit: `scan_games` 15 minutes,
`apply_patch`, `restore_backup` and `restore_via_steam` 4 hours, `fix_codecs`
5 minutes, `steam_changes_apply` 10 minutes. A job past its limit becomes
`failed` and the next job starts; the stuck work cannot be killed and may
still finish in the background (a line is added to its logs; the result is
dropped). On `stop` such leftovers get 30 more seconds.

A game is changed by one action at a time (the desktop window and the daemon
share the lock). A job that finds its game busy logs
"Waiting for another VNPM action on this game to finish...", can be cancelled
while it waits, and gives up after 15 minutes with result
`"success": false, "error_code": "install_busy"`.

Waiting jobs are capped at 64. A running job does not take a slot. The next
long call raises `job queue is full` and stores nothing. That message does not
contain `socket` or `connection`. Finished jobs are capped at 64.

## Steam changes (Decky plugin)

Steam keeps `localconfig.vdf` and `shortcuts.vdf` in memory and writes them
back when it exits, so VNPM never writes those files while Steam runs:

- **Desktop Mode:** the window refuses the write and offers
  "Exit Steam and apply" (`steam -shutdown`, wait for Steam to exit, then write).
  `install.sh` and `uninstall.sh` print the same advice and skip their Steam step.
- **Game Mode:** Steam always runs. The change goes into a pending queue
  (`$VNPM_SHARE_DIR/steam-pending.json`, default `~/.local/share/vnpm`). The
  plugin applies it through `SteamClient` when it is connected and said it can.
  Anything else stays *pending until Steam is closed* and is applied the next time
  the window or the daemon starts (or `steam_changes_apply` runs) with Steam closed.

### Change kinds

Each pending change has `id`, `kind`, `queued_at`, `plugin_failed` and:

| `kind` | Fields | SteamClient call the plugin makes |
|---|---|---|
| `luna_option` | `app_id`, `enabled`, `is_non_steam`, `wrapper_path` | read the app's current launch options, ask `steam_launch_options_compute`, then `SteamClient.Apps.SetAppLaunchOptions(app_id, launch_options)` |
| `clear_luna` | `wrapper_path` | for every app whose options contain `wrapper_path`: compute with `enabled: false`, then `SetAppLaunchOptions` |
| `add_shortcut` | `game_path`, `app_name`, `replace_same_name` | `SteamClient.Apps.AddShortcut(...)` |
| `remove_shortcut` | `app_name`, `appid_32` and/or `exe_path` (at least one) | `SteamClient.Apps.RemoveShortcut(...)` |

A newer change for the same target (same app for `luna_option`, same
`game_path` for `add_shortcut`, same `appid_32`/`exe_path` for
`remove_shortcut`) replaces the older one.

Shortcut rules (the same for the file writer and the plugin):

- A shortcut is matched by its exact executable (`Exe`) or by the appid
  computed from it, never by its name. `app_name` is only a label.
- `add_shortcut` updates an existing shortcut for the same executable and keeps
  its launch options, play time and tags. If only a *different* shortcut has the
  same name, it is left alone and the change fails, unless
  `replace_same_name` is true: the user was asked and agreed to replace it.
  The plugin must not replace such a shortcut on its own; report `ok: false`.
- `remove_shortcut` removes only the shortcut with that `appid_32` or
  `exe_path`. Another shortcut with the same name stays.
- VNPM copies `shortcuts.vdf` to `shortcuts.vdf.vnpm-<time>.bak` (newest five
  kept) before each write.

### Flow

1. `steam_client_hello` with the kinds the plugin can apply. Send it when the
   plugin loads and at least every 120 seconds; after 120 seconds without a hello
   or `steam_changes_list` the plugin counts as disconnected, and the window shows
   new changes as pending until Steam is closed.
2. `steam_changes_list` returns the pending changes of those kinds that the
   plugin has not failed yet.
3. For each change: apply it through `SteamClient`, then `steam_change_done`.
4. On any error, or when `SteamClient` is missing, report `ok: false`. The
   change stays pending until Steam is closed and is not offered to the plugin again.

### `steam_client_hello` (immediate)

Params: `{ "capabilities": ["luna_option", "remove_shortcut"], "plugin_version": "1.0.0" }`.
`capabilities` must be a list; unknown kinds are dropped. Result:
`{ "protocol": 1, "accepted": ["luna_option", "remove_shortcut"], "pending": 2 }`.

### `steam_changes_list` (immediate)

No params. Result: `{ "changes": [ { "id": "<id>", "kind": "luna_option", ... } ], "label": "pending until Steam is closed" }`.

### `steam_launch_options_compute` (immediate)

Params: `{ "current": "<options now>", "wrapper_path": "<path>", "enabled": true }`.
Result: `{ "launch_options": "<options to set>" }`. This is the same insert or
strip VNPM uses for the files, so both routes produce the same text.

### `steam_change_done` (immediate)

Params: `{ "change_id": "<id>", "ok": true }` or
`{ "change_id": "<id>", "ok": false, "error": "<why>" }`. Result:
`{ "id": "<id>", "status": "applied" }` (removed from the queue),
`{ ..., "status": "pending", "label": "pending until Steam is closed" }` (failed,
kept for the Steam-closed path), or `{ ..., "status": "missing" }`.

### `steam_changes_status` (immediate)

No params. Result: `{ "steam_running": bool, "plugin_capabilities": [...], "label": "...", "changes": [ { ..., "description": "..." } ] }`.

### `steam_changes_apply` (job)

No params. Returns a job ticket. The job result is
`{ "applied": [...], "failed": [...], "pending": n, "steam_running": bool, "busy": bool }`.
While Steam runs nothing is applied (`steam_running: true`). The daemon also
queues this job when it starts and the queue is not empty.

## Start

```bash
vnpm --daemon
```

`--service` is the same flag. The installed launcher is
`~/.local/share/vnpm/bin/vnpm`.
