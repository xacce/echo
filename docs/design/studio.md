# Studio: every runner on the machine in one page

Status: implemented. Task 1 of 2.

## Why

A machine has many projects, each with its own runner. Today a runner is seen only from inside its project
(`run runner status`). Studio is one small always-running service per machine: it knows every runner that ever
started on it, shows which are alive and what they do, and starts or stops them. No project is added by hand:
a runner that started once is in Studio.

## Goals

- A local web page, `http://echo.localhost:4747` (and `http://echo.localhost` where port 80 is free and
  allowed). Windows, Linux, macOS; any user, no admin rights, no setup step.
- Runs always: up after a reboot, back after a crash. Light: standard library Python, one process, no build.
- Runners report themselves; Studio keeps every runner it has seen, alive or not.
- The page: the list of runners (project, alive or dead, last seen, busy threads); a project's page with its
  runs in work, tasks by status, the runner's last events; buttons start, stop, forget.

## Non-goals

- Studio starting runners by itself (after a reboot, after a crash). The user starts them from the page.
- Reading agents' chats, editing tasks from the page. Later.
- Logins, tokens, remote access.

## Decisions

- **Where the code lives**: this repo, bundle `studio` (`scripts/studio.py`, `scripts/studio_lib/`, the page in
  `scripts/studio_lib/static/`). The `runner` bundle includes it. Studio's version is echo's version.
- **Install = the runner**: when a runner starts it asks `GET /api/health`. No answer: it copies Studio from its
  project's `_echo/scripts/` into the user's folder, registers autostart and starts it. An older version
  answers: the runner asks it to exit (`POST /api/exit`), copies the newer one over it and starts it. A newer
  version answers: nothing to do. So Studio appears with the first runner and updates with the newest echo.
  Also by hand: `python _echo/echo.py run studio start|open|status|install|stop|uninstall`.
- **User's folder**: Windows `%LOCALAPPDATA%\echo\studio`, Linux `$XDG_DATA_HOME/echo/studio`
  (`~/.local/share/...`), macOS `~/Library/Application Support/echo/studio`. Code in `app/`, the database in
  `studio.db` next to it: an update replaces `app/` only.
- **Autostart, user level only**: Windows: `HKCU\...\Run` with `pythonw.exe` (no console window).
  Linux: a `systemd --user` unit with `Restart=always` and `loginctl enable-linger` (allowed for oneself on
  Ubuntu; a failure is fine); no systemd user session: `crontab @reboot`. macOS: a LaunchAgent with
  `KeepAlive`. Whichever way fails, the next runner start brings Studio back: the runner is the safety net.
- **Protocol**: one call. The runner sends `POST /api/beat` at its start and then every 10 s, in its own thread
  with a 1 s timeout; errors are ignored: a runner never depends on Studio. The beat carries everything:
  project root (the main checkout, the runner's key), name, pid, host, started, threads, busy, echo version,
  `sys.executable`, `PATH`. Studio upserts it, so a restarted Studio relearns all live runners in 10 s.
  A stopping runner sends `{"stopped": true}`. No beat for 30 s: dead.
- **Details are read, not pushed**: a project's page runs the project's own CLI, `run runner status --json`,
  `run runner log --json`, `run tasks list --json`, with the project's last python. The CLI JSON is the
  contract (as `tasks.md` promised outside software); the database schema stays the runner's. A project folder
  that is gone shows as missing.
- **Start and stop**: `run runner start --detach` / `run runner stop` in the project's root, with the python and
  `PATH` of its last beat, so the agents (claude, codex) are found even when Studio was started by systemd
  with a bare environment. The runner lives until a reboot or a stop.
- **Address**: port 4747, `ECHO_STUDIO_PORT` overrides (the runner reads it too). `*.localhost` resolves to
  127.0.0.1 in every browser by itself, no hosts file. Port 80 in addition, with the default port only, when it
  binds (Windows: usually; Linux: needs a privilege, so usually not); taken: tried again every 10 s (a Studio
  being replaced still holds it for a moment).
- **Tests**: `ECHO_STUDIO=0` for every test (set in `tests/__init__.py`); Studio's own tests run it on a free
  port in a temp folder with `ECHO_STUDIO_AUTOSTART=0`.
- **Safety, invisible**: listens on 127.0.0.1 only; refuses a `Host` other than localhost, 127.0.0.1 and
  echo.localhost (DNS rebinding); a POST needs JSON and an `Origin` that is Studio's or none (another site's
  page cannot press start). Nothing for the user to set up.
- **Page**: one static HTML file with plain JS; polls `/api/runners` every 3 s, a project's details while it
  is open. Server: `ThreadingHTTPServer`.
- **Pipeline**: a project's first tab renders the project's own `echo status --json` (docs/design/status.md) and
  nothing else: its three blocks, in work -> done, not in dev -> in dev, not in a version, the items with their
  state, detail and link, each block's title, summary and hold, and block 3's heads/version/migrations line, its
  commits, its migrations and the staging cards under core's `staging_report.label`. In-work cards show only the
  name, progress and the one line of what happens now; the branch and date stay on the staging cards. Studio
  gathers nothing and words nothing: core owns the titles, summaries, holds and the hung items, and the tab loads
  them when it opens and on a Refresh button, never by polling (the status reporters read git and the stores). A
  block or a reporter is the JSON's; an older project's status (no such command) is one error line, never a crash.

## Studio's database

`runners(root PRIMARY KEY, name, host, pid, started, last_beat, stopped, threads, busy, version, python, path,
first_seen, forgotten)`. Forget sets `forgotten`; a new beat from that root clears it.

## API

| | |
|---|---|
| `GET /` | the page |
| `GET /api/health` | `{version, pid}` |
| `POST /api/beat` | a runner's beat |
| `GET /api/runners` | every runner not forgotten, with `alive` and `missing` |
| `GET /api/runners/details?root=` | the runner's status and last events (the project's CLI) |
| `GET /api/tasks?root=` | every task in full and the statuses in order (`tasks list --json`, `tasks statuses --json`) |
| `GET /api/tasks/log?root=&id=` | one task's log |
| `GET /api/status?root=` | the project's `echo status --json`, verbatim (the Pipeline tab) |
| `GET /studio.js`, `/studio.css` | the page's script and style |
| `POST /api/runners/start` / `stop` / `forget` | `{root}` |
| `POST /api/exit` | Studio exits (an update) |

## Slices

1. Bundle `studio`: server, database, beat, health, exit, the list page; `run studio start|stop|open`.
2. The runner beats and starts Studio when it does not answer; version check and update.
3. Autostart on Windows, Linux, macOS (`run studio install|uninstall`, called by the runner).
4. The project's page: details through the CLI; start, stop, forget.
5. Tasks (task 2): a project's page has tabs Overview, Tasks, Graph. Tasks: a table with filters (text over id,
   title, type, labels, areas; statuses as toggles; type, label, area; ready to run). Graph: the dependencies
   left to right, a column per longest chain, order in a column by barycenters, dashed edge = waits for a task not
   done; same filters; zoom. A task's card (from both): status, labels, areas, depends on / needed by, sections,
   fields, findings, time per status, the log on demand. Running tasks pulse. Read only. `?root=&tab=&task=` in
   the address opens a project, a tab, a task.
6. Pipeline (task 108): the first tab draws the project's `echo status --json` in its three blocks; a Refresh
   button; no polling. Studio's server passes the CLI JSON through untouched.
