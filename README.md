# H.E.R.B.I.E.

A small robot who lives on your Mac desktop. He keeps time while you focus, tracks how much
you've really studied, and does little laptop chores when you ask. Personal, single-user,
and entirely local: no cloud, no accounts, no API keys. (Shown as H.E.R.B.I.E.; the code,
folders and commands are just `herbie`.)

## Features

- **Focus sessions:** countdown, Pomodoro (25/5 by default) or open-ended stopwatch, with
  pauses. A progress ring sits beside him; he stays quiet and never shows your subject.
  If the app quits mid-session he asks you to resume or close it next launch.
- **Stats:** today's total, per-subject totals, last 7 days, current and best streak against
  a daily goal, full history you can edit or delete.
- **Assistant (Ollama, local):** click him or press **Cmd+Shift+H** and type. Small talk, plus
  tools for focus, Spotify, to-dos with due dates, timers/reminders, opening apps, files and
  URLs, volume, Do Not Disturb, and math. Deleting anything asks Yes/No first.
- **Reminders** float him over to tell you.
- **Roaming:** when idle he flies around the screen now and then (switch and speed in the panel).
- **Skins:** swap his look (see below).

He does not monitor anything (no browsing, apps, keystrokes or screen) and only acts when asked.

## Requirements

- macOS on Apple Silicon
- [Node.js](https://nodejs.org) (npm) and [uv](https://docs.astral.sh/uv/) (`brew install node uv`);
  uv fetches Python 3.12 itself
- [Ollama](https://ollama.com) for chat only (`brew install ollama`). Everything else works without it.

## Setup (fresh clone)

```sh
git clone https://github.com/trishashenoy1-stack/herbie.git ~/herbie
cd ~/herbie
npm --prefix app install        # Electron
(cd backend && uv sync)         # Python dependencies
ollama pull qwen3:8b            # the chat model (~5 GB)
scripts/install                 # optional: herbie-up/herbie-down aliases + Herbie.app
```

## Start and stop

| How | Start | Stop |
| --- | --- | --- |
| **Herbie.app** (after `scripts/install`) | Spotlight → "Herbie", or drag it to the Dock | Right-click him → **Quit H.E.R.B.I.E.** |
| **Aliases** | `herbie-up` (background; log in `~/.herbie/logs/herbie.log`) | `herbie-down`, or right-click → Quit |
| **Foreground** | `npm run dev` from the repo root | Ctrl+C, or right-click → Quit |

All three run the same thing: the backend, then the app. Quitting stops the app, the backend
and Ollama if Herbie started it. `herbie-up` twice is harmless. Open a new terminal (or
`source ~/.zshrc`) after `scripts/install` for the aliases. Herbie.app has no custom icon.

**Launch at login (not set up):** System Settings → General → Login Items → **+** → pick
`~/Applications/Herbie.app`. Remove it from the same list to undo.

CLI (backend must be up): `cd backend && uv run herbie start "Reading" 50`, `pause`, `resume`,
`status`, `end`, `chat "…"`.

## Ollama

Only chat uses it. When the backend starts it checks `http://127.0.0.1:11434`:

- already running (menu-bar app, `brew services`, a terminal): used, **never stopped**;
- not running: Herbie runs `ollama serve` and stops it when he quits (a pid file in
  `~/.herbie/ollama.pid` covers a backend that was killed hard). Its log is
  `~/.herbie/logs/ollama.log`;
- not installed or fails to start: nothing else is affected; chat says what's wrong.

Every request sends `keep_alive: 2m`, so the model leaves memory about two minutes after your
last message. A remote `HERBIE_OLLAMA_URL` is never started or stopped.

The default model is `qwen3:8b` (supports tool calling, ~5 GB, comfortable on an M-series Mac).
Another tool-capable model works: `HERBIE_MODEL=<name>`.

## Environment variables

| Variable | Meaning | Default |
| --- | --- | --- |
| `HERBIE_MODEL` | Ollama model | `qwen3:8b` |
| `HERBIE_OLLAMA_URL` | Ollama address | `http://127.0.0.1:11434` |
| `HERBIE_MANAGE_OLLAMA` | `0`: never start/stop Ollama | on |
| `HERBIE_DB` | SQLite file | `~/.herbie/herbie.db` |
| `HERBIE_PORT` | Port for `npm run dev` | `8765` |
| `HERBIE_URL` | Backend address the app and CLI use | `http://127.0.0.1:8765` |
| `HERBIE_SKIN` | Skin folder name in `app/skins/` | `classic` |

Developer aids: `HERBIE_ROAM_FAST=1` (fly every 2–4 s), `HERBIE_ROAM_LOG=1` (print positions),
`HERBIE_CAPTURE=out.png` (+ `HERBIE_CAPTURE_SCRIPT`, `HERBIE_CAPTURE_AFTER_MS`) saves a
screenshot of the window and quits. Test windows are clickable and always on top, so point them at
a scratch backend (`HERBIE_DB`, `herbie serve --port`, `HERBIE_URL`), never your real one.

## Custom skins

Make `app/skins/<name>/` with one image per state: `idle`, `focusing`, `talking`, `break`,
`celebrating` (SVG, PNG, WebP or GIF; a missing state falls back to idle) and a `skin.json`:

```json
{ "name": "My robot", "width": 150, "height": 150,
  "timing": { "bobSeconds": 3.2, "talkMs": 4000, "celebrateMs": 4500 } }
```

Run with `HERBIE_SKIN=<name> npm run dev`. States are found by file name; set `"states"` in
the JSON to map them yourself. See `app/skins/classic/` for an example.

## Do Not Disturb

macOS has no scripting interface for it, so create two Shortcuts once (Shortcuts app → new
shortcut → **Set Focus**: Do Not Disturb, turn on / turn off) named exactly
**`Herbie DND On`** and **`Herbie DND Off`**. Without them he tells you what's missing.

## Tests

```sh
npm test                                     # JS + Python
cd backend && uv run ruff check . && uv run pytest
```

Tests use a mocked model and command runner: no Ollama, Spotify or Mac settings are touched.

## Troubleshooting

- **Start is greyed out / "backend is out of date":** an old backend is still on port 8765.
  `npm run dev` prints its PID; `kill <pid>` (or `herbie-down`) and start again.
- **"Can't reach my brain" / model missing:** Ollama isn't installed or running, or the model
  isn't pulled. Run `ollama pull qwen3:8b`; see `~/.herbie/logs/ollama.log`. Focus, stats,
  tasks and timers keep working.
- **Spotify permission prompt:** the first Spotify command makes macOS ask whether the app
  that started Herbie (Terminal, or the launcher) may control Spotify. Allow it; to change
  it later: System Settings → Privacy & Security → Automation. He never launches Spotify.
- **Herbie.app does nothing:** it posts a notification if startup fails; read
  `~/.herbie/logs/herbie.log`.
- **Hotkey does nothing:** another app may own Cmd+Shift+H; click him instead.

Architecture and rules for contributors are in [CLAUDE.md](CLAUDE.md).
