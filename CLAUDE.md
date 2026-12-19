# Herbie — focus companion + laptop assistant

Herbie is a virtual desktop companion with two jobs:
1. **Focus mode:** I start a focus session, Herbie keeps time, and he tracks how long
   I've actually studied — per day, per subject, with streaks.
2. **Laptop assistant:** does small everyday tasks when I ask (Spotify, to-dos, timers...)
   and chats casually through a tiny local model.

## Platform
- macOS on Apple Silicon (M-series). Personal use only, single user.

## Scope
- Herbie does NOT monitor anything: no browsing, app, keystroke, idle or screen tracking.
  Focus time is whatever I log through sessions. (A browsing watcher may come later;
  don't build it unless I ask.)
- He only acts when I ask.

## Focus mode
- A session has: subject/intent (optional), mode, start/end, pauses.
  - The subject field starts blank, with no placeholder text. Left blank, the session
    is saved as "Focus" (`DEFAULT_SUBJECT` in `sessions.py`, mirrored in
    `renderer/view.js`). "Focus" isn't offered as a recent-subject quick pick.
  - Modes: countdown (e.g. 50 min), Pomodoro (25/5 by default, configurable), or
    open-ended stopwatch.
- Focused time = session time minus pauses/breaks. Store every pause.
- During a session Herbie shows a small progress ring/timer beside him and stays quiet.
  Breaks put him in sleepy mode. Pomodoro transitions get one short line from him.
  He never shows the session subject during a session: not beside him, not under the
  timer, not in the panel, not in his lines (including the crash resume/close prompt).
- At the end: short in-character celebration + summary (focused minutes, subject). An
  untitled ("Focus") session's summary just says e.g. "25 min focused".
- If the app quits mid-session, resume or close it properly on next launch (no lost time,
  no runaway sessions; ask me which).
- Stats: today's total, per-subject totals, last 7 days, current and best streak
  (a day counts if focused time ≥ a configurable minimum, default 30 min), full history.
  I can edit or delete a past session (delete needs confirmation).

## Assistant
- Opened by clicking Herbie or a global hotkey (Cmd+Shift+H): a small chat/command box.
  Voice comes later.
- `backend/assistant.py` — LLM agent loop with tool calling. Tools live in
  `backend/tools/`, one file per group, each with a clear schema and docstring.
  Fixed allow-list only — never arbitrary shell commands.
- Tools:
  - `focus` — start/pause/resume/end sessions, "how long have I studied today?"
  - `spotify` — play/pause, next, previous, volume, what's playing (AppleScript via
    `osascript`, no API key). Later maybe: Spotify Web API (OAuth; Premium for playback).
  - `tasks` — add / list / complete / delete to-dos with optional due dates (SQLite).
    Herbie floats over to remind me when something is due.
  - `timers` — timers and reminders ("remind me in 20 min to drink water").
  - `system` — open an app, file, folder or URL; volume; Do Not Disturb; battery.
  - `math` — arithmetic, unit conversion, symbolic math with SymPy.
- Anything that deletes, moves, sends or overwrites needs my "yes" first (Yes/No
  buttons in his speech bubble).
- Small talk: a tiny local chatbot via Ollama (small model, ~1–4B params) handles casual
  chat ("hi", "tell me a joke"). `backend/router.py` sends each message to small talk
  (Ollama) or the tool agent: quick rules first, then a one-word CHAT/TASK label from the
  Ollama model if unsure. Ollama runs at `http://127.0.0.1:11434`; if it's down, fall
  back to the main LLM.
- Main LLM provider is swappable behind one interface: Anthropic API (default,
  small/fast model) or Ollama. Key from env var `ANTHROPIC_API_KEY`, never hard-coded.

## Architecture (keep these pieces separate)
- `backend/` — Python 3.12, FastAPI on `127.0.0.1:8765` (never bind to 0.0.0.0).
  uv project; code lives in the `backend/herbie/` package (so module paths below are
  `backend/herbie/<name>.py`), tests in `backend/tests/`.
  - `sessions.py` — focus session logic and time math. All time math derives from
    `focused_intervals()`; pure functions take `now`, the service takes an injectable clock.
  - `stats.py` — totals, per-subject, streaks, history queries.
  - `db.py` — SQLite at `~/.herbie/herbie.db` (override with `HERBIE_DB`); timestamps
    stored as UTC ISO strings. A lock file next to the DB keeps it to one backend at a time.
  - `api.py` — FastAPI app (`create_app()`), `cli.py` — `herbie` CLI that talks to it.
  - `assistant.py`, `router.py`, `tools/` — see Assistant.
  - WebSocket `/ws` pushes timer ticks, session events, reminders and replies to the app.
    `events.py`: a `Watcher` diffs session state each second and after every API call,
    so each event is sent exactly once: `hello` (on connect), `tick`, `session_started`,
    `status`, `pomodoro_phase`, `session_ended`.
  - Requests carrying an `Origin` header (i.e. from a browser) are refused, HTTP and WS.
    Herbie's own clients (CLI, Electron main process) send none.
  - Crash recovery: the backend heartbeats `last_seen_at`; on startup an open session
    gets a `recovery` pause from `last_seen_at` and is flagged until the app answers
    `POST /session/recovery {action: resume|close}`.
  - Run: `cd backend && uv run herbie serve`; checks: `uv run ruff check . && uv run pytest`.
- `app/` — Electron frontend. Transparent, frameless, always-on-top window. Herbie is
  loaded as a swappable skin from `app/skins/<name>/` (one image per state + skin.json)
  with shared CSS animations on top. Click-through except on the character and panels.
  - Vanilla JS, no bundler; Electron is the only npm dependency.
  - `main.js` (window, click-through, drag, IPC) · `preload.cjs` (the renderer's only API)
    · `src/backend.js` (REST + `/ws` client; only the main process talks to the backend,
    through a fixed route allow-list) · `src/skins.js` (skin loader/validator).
  - `renderer/view.js` holds pure display logic (ring, art state, Herbie's lines) and is
    unit-tested; `renderer/renderer.js` is the DOM glue.
  - Skin states: idle, focusing, talking, break, celebrating (svg/png/webp/gif); missing
    states fall back to idle. Pick a skin with `HERBIE_SKIN=<name>`.
  - Run both: `npm run dev` from the root (reuses a backend already on 8765;
    `HERBIE_PORT` for another port). Tests: `npm test` from the root runs JS + Python.
  - `HERBIE_CAPTURE=out.png` (+ optional `HERBIE_CAPTURE_SCRIPT`) screenshots the window
    and quits, for checking UI changes.

## Herbie's personality
Eager, upbeat lab-assistant robot. Short sentences, light humor, never guilt-trippy.
1–2 lines max.

## Conventions
- Python: type hints, `ruff`, `pytest`, `uv` for deps.
- Tests for logic: session time math (pauses, Pomodoro, crash recovery, sessions
  crossing midnight), streaks, router, tool calls (mocked LLM).
- Small commits per feature. Update this file when the architecture changes.
- Ask me before adding heavy dependencies.