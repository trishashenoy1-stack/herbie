# Herbie — focus companion + laptop assistant

**Naming:** he is shown to me as **H.E.R.B.I.E.** (bubbles, panel title, notifications,
screen-reader labels, the way he refers to himself: the persona prompt tells the model to
write it that way). Everything else stays "herbie": code identifiers, the package, the
`herbie` CLI command, `~/.herbie`, env vars, the "hey herbie" wake word and this file's
prose. The router treats "herbie" and "H.E.R.B.I.E." alike as a name in greetings.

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
  - The minimum is the **daily goal** (`settings.daily_goal_minutes`, editable in the
    Stats tab). Days are local calendar days; a session crossing midnight counts on both.
  - Current streak ends today if today already meets the goal, else yesterday: an
    unfinished today never breaks it. Best = longest run ever, at the current goal.
  - Herbie says one line (with a celebration) when today first reaches the goal, and a
    "new record" line instead when that also makes a new best streak of 2+ days. Goal
    changes, edits and deletes never trigger it.
  - Per-subject totals count finished sessions only, so the running session's subject
    never shows in the panel. Today's total and the 7-day chart include it, live.
  - Edits: subject and start/end times of finished sessions; no overlaps, nothing in the
    future; pauses are clipped to the new times. Delete is confirmed with Yes/No in
    Herbie's bubble. The open session can't be edited or deleted.

## Assistant
- **Ollama only.** All language-model work runs locally through Ollama at
  `http://127.0.0.1:11434`. No Anthropic API, no cloud LLM, no API keys anywhere. The
  model is `HERBIE_MODEL` (default `qwen3:8b`: ~8B, supports tool calling, ~5 GB, runs
  well on an M-series Mac; `ollama pull qwen3:8b`). One model serves both small talk and
  the tool agent. If Ollama isn't running or the model isn't pulled, Herbie says so in
  his bubble (with the fix) instead of failing.
- **Ollama on demand** (`backend/herbie/ollama_proc.py`): when `herbie serve` starts it checks
  Ollama in the background; if it isn't up it runs `ollama serve` (log `~/.herbie/logs/ollama.log`,
  pid `~/.herbie/ollama.pid`) and stops it on shutdown, **only if Herbie started it**. One that
  was already running is never touched. A leftover from a hard-killed backend is adopted via the
  pid file. Remote `HERBIE_OLLAMA_URL`s are never managed; `HERBIE_MANAGE_OLLAMA=0` turns it off.
  Failures are logged only: nothing but chat depends on Ollama. Every request sends
  `keep_alive: 2m` (`KEEP_ALIVE` in `llm.py`) so the model unloads soon after chatting stops.
- Opened by clicking Herbie or the global hotkey Cmd+Shift+H: a small chat box beside
  him. Replies show in his speech bubble; long ones expand into the panel's Chat tab.
  The full panel (Focus / Stats / Tasks / Chat) is one click away from the chat box.
  Voice comes later.
- `backend/assistant.py` — agent loop with tool calling on the Ollama model. Tools live in
  `backend/tools/` (package `herbie.tools`), one file per group, each with a short
  description and a JSON schema. Fixed allow-list only: no shell access, no arbitrary
  commands. Only fixed `osascript` / `open` / `shortcuts` calls with validated arguments.
- Local models are unreliable with tools, so: tool descriptions are short; **every tool
  call is validated** (known tool, argument names/types/ranges) before it runs; an invalid
  call is never guessed at or retried. Herbie asks me to rephrase instead.
  - **Least privilege per message:** the agent is only offered the tool groups the message
    is about (`router.tool_groups`: "pause the music" gets Spotify, never the focus
    tools). A message with no clue gets **read-only** tools only (`Tool.readonly`), so a
    bare "work" can't start a session. A call to a tool that wasn't offered is invalid.
  - A job-sounding message answered with no tool call (the model just *says* "Done!")
    gets one nudge to call the tool or say it was only chat.
  - References like "the ODE task" resolve by id or title text (filler words ignored,
    extra words tolerated); two matches are never guessed between.
- Conversation history is kept per day (SQLite, last 10 messages go to the model, older
  days are not sent and are pruned after 7 days).
- Tools:
  - `focus` — start/pause/resume/end sessions, "how long have I studied today?"
  - `spotify` — play/pause, next, previous, volume, what's playing (AppleScript via
    `osascript`, no API key). Later maybe: Spotify Web API (OAuth; Premium for playback).
  - `tasks` — add / list / complete / delete to-dos with optional due dates (SQLite).
    Herbie floats over to remind me when something is due.
  - `timers` — timers and reminders ("remind me in 20 min to drink water").
  - `system` — open an app, file, folder or URL; volume; Do Not Disturb. (Battery later.)
  - `math` — arithmetic, unit conversion, symbolic math with SymPy.
- Anything that deletes, moves, sends or overwrites needs my "yes" first (Yes/No
  buttons in his speech bubble). The agent never runs those directly: it stages the call,
  `/chat` answers with a confirmation, and `/chat/confirm` runs or drops it.
- `backend/router.py` sends each message to plain small talk (no tools, Herbie's
  personality) or to the tool agent: quick rules first, then a one-word CHAT/TASK label
  from the same Ollama model if the rules can't tell (an unclear label means TASK: the
  agent can chat too).

## Architecture (keep these pieces separate)
- `backend/` — Python 3.12, FastAPI on `127.0.0.1:8765` (never bind to 0.0.0.0).
  uv project; code lives in the `backend/herbie/` package (so module paths below are
  `backend/herbie/<name>.py`), tests in `backend/tests/`.
  - `sessions.py` — focus session logic and time math. All time math derives from
    `focused_intervals()`; pure functions take `now`, the service takes an injectable clock.
  - `stats.py` — totals, per-subject, streaks (pure `streaks()`), daily goal setting,
    local timezone (`local_tz()`, DST-aware). Endpoints: `GET /stats/summary`,
    `GET /stats/history?limit&offset`, `PATCH`/`DELETE /sessions/{id}`,
    `GET`/`PUT /settings`. Schema v2 adds the `settings` table.
  - `db.py` — SQLite at `~/.herbie/herbie.db` (override with `HERBIE_DB`); timestamps
    stored as UTC ISO strings. A lock file next to the DB keeps it to one backend at a time.
  - `api.py` — FastAPI app (`create_app()`), `cli.py` — `herbie` CLI that talks to it.
  - Assistant modules (see Assistant): `llm.py` (Ollama client, typed errors, status),
    `router.py`, `assistant.py` (agent loop, staging, per-day history), `tools/` (one file
    per group; `base.py` = schema validation + allow-list; `runner.py` = the only way to
    touch the OS: `osascript`/`open`/`shortcuts`, no shell; math runs SymPy in a separate
    sandboxed process), `timeparse.py` (the model passes the user's words, "monday" or
    "10 min"; this resolves them, never the model), `todo.py`, `reminders.py` (+ `Notifier`),
    `chatlog.py`. Schema v3 adds `tasks`, `reminders`, `chat_messages`.
  - Endpoints: `POST /chat {message}` (always 200; `kind` = chat|tool|confirm|clarify|error,
    `problem` = ollama_down|model_missing|…), `POST /chat/confirm {id, approve}`,
    `GET /chat/history`, `GET /chat/status`, `GET /tasks?status=open|done|all`,
    `POST /tasks/{id}/done {done}`. `create_app(model=, runner=, app_dirs=)` inject the
    model and command runner, so tests never need Ollama or touch the Mac.
    CLI: `herbie chat "…"` (asks y/N for deletions).
  - The assistant logs each tool call (name + arguments) to the backend console.
  - WebSocket `/ws` pushes timer ticks, session events, reminders and due tasks to the app.
    `events.py`: a `Watcher` diffs session state each second and after every API call,
    so each event is sent exactly once: `hello` (on connect), `tick`, `session_started`,
    `status`, `pomodoro_phase`, `session_ended`, `goal_reached`, `stats_changed`,
    `reminder`, `task_due`, `tasks_changed`. Reminders and due tasks are marked delivered
    only once a client received them (`Hub.broadcast` returns the count), so they queue
    while the app is closed and arrive (with `late_seconds`) on the next launch.
    Ticks carry `today` ({date, seconds, goal_minutes, goal_met}) so the Stats tab
    updates live without refetching.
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
  - `main.js` (window, click-through, drag, IPC, the Cmd+Shift+H global hotkey, float-over
    for reminders) · `preload.cjs` (the renderer's only API) · `src/backend.js` (REST +
    `/ws` client; only the main process talks to the backend, through a fixed route
    allow-list; `{id}` and query params must be integers, except `status`, which must be
    open|done|all; chat routes get a 120 s timeout, the rest 5 s) · `src/skins.js` (skin
    loader/validator) · `src/float.js` (where Herbie floats to).
  - **Roaming** (`src/roam.js` pure geometry/target picking/paths, `src/roamer.js` the
    `Roamer` state machine with injected clock/rng/adapter, both unit-tested). When nothing
    is going on he flies to a random spot on the current screen every 5–15 s: a snappy glide
    (quick off the mark, slight overshoot, settles; kept on screen), leaning up to 28° into the
    flight with a speed trail up to 240 px (cut where the window ends), or a trick: loop,
    zigzag, quick spin, zip to the far edge, or an excited burst of 2–3 hops (never the same
    trick twice running; zoomier settings pick tricks more often). Speeds (px/s): chill 450,
    normal 900, zoomy 1800. Between trips he drifts in a small CSS-only circle (class `wander`,
    GPU-composited, so idle costs no timer; off during sessions, panel, chat and bubbles). Only the main
    process moves the window (~60 fps timer that exists only while flying; no timer when
    parked). Rules: roam only if enabled and the renderer says it's allowed (`roamAllowed`
    in `view.js`: no session, panel, chat box, bubble, thinking or celebration); otherwise
    he flies straight home (≤ 0.9 s). Home = where I last dragged him; roaming never moves
    it. A session start, opening the chat/panel, or a reminder sends him home first.
    Stays inside the work area (menu bar and Dock excluded). If the cursor comes within
    80 px of him he drifts away, but only if the cursor is moving slowly (< 250 px/s), so
    a mouse heading for a click can still reach him. Clicking mid-flight stops him
    (`roam-stop`) and opens the chat, and he flies home as it opens.
    macOS keeps a window's top edge inside the work area, so while roaming the window
    shrinks to a compact strip (240 px wider to the left, for the trail) that keeps his screen
    position and grows back to full size at home. Click-through while he moves: main checks the real cursor each frame
    and tells the renderer (`over`) whether to be clickable.
    Settings (panel footer: Roaming switch, speed chill/normal/zoomy) persist in
    `<userData>/roam.json`; the home position in `window.json`. macOS Reduce motion only
    sets the first-launch default to off (a saved choice wins) and hides the trail.
    Dev aids: `HERBIE_ROAM_FAST=1` (a trip every 2–4 s), `HERBIE_ROAM_LOG=1` (prints
    positions), `HERBIE_CAPTURE_AFTER_MS` (delay before the screenshot).
  - Clicking Herbie (or the hotkey) opens the chat box above him (no placeholder text; ☰
    opens the full panel; it closes itself after 30 s idle; Esc closes it first, then the
    panel). `renderer/chat.js` is the box and Chat tab, `tasks.js` the Tasks tab (tick
    off / reopen; add and delete go through chat), `chat-view.js` the pure tested logic
    (long-reply rule: > 150 chars or > 3 lines is trimmed in the bubble and opens the Chat
    tab), `dom.js` the shared `h()` helper. Reminders and due tasks are sticky bubbles with
    "Got it" (and "Done" for tasks); Herbie floats to the middle of the screen, then back.
    A destructive request shows a Yes/No bubble; nothing runs until "Yes".
  - The panel has Focus, Stats, Tasks and Chat tabs. `renderer/stats.js` is the Stats tab's DOM,
    `renderer/stats-view.js` its pure (tested) logic. Charts follow the dataviz rules:
    one hue (`--chart: #0d9488`, ≥3:1 on the card), hover/focus tooltips, an sr-only
    table. The page CSP blocks inline `style=""`: set styles via `element.style`.
  - `renderer/view.js` holds pure display logic (ring, art state, Herbie's lines) and is
    unit-tested; `renderer/renderer.js` is the DOM glue.
  - Skin states: idle, focusing, talking, break, celebrating (svg/png/webp/gif); missing
    states fall back to idle. Pick a skin with `HERBIE_SKIN=<name>`; the default is `classic` (silver
    egg-bodied robot, camera-lens eyes, blue "4" badge); `robot` is the original round placeholder.
  - Start/stop helpers in `scripts/`: `herbie-up` (backgrounds `npm run dev`, logs to
    `~/.herbie/logs/herbie.log`), `herbie-down` (SIGTERM to the launcher, which stops the app,
    the backend, then Ollama if ours), `install` (adds the aliases to `~/.zshrc` between
    `# >>> herbie >>>` markers and builds `~/Applications/Herbie.app`, a tiny launcher that runs
    `herbie-up` with a full PATH and exits; right-click → Quit stops everything).
    `app/scripts/dev.mjs` writes `~/.herbie/dev.pid` (default port only) for `herbie-down`.
    No launch-at-login by design (see README for the manual steps).
  - Run both: `npm run dev` from the root (reuses a backend already on 8765 if it is
    current, and refuses with the PID to `kill` if it is out of date; `HERBIE_PORT` for
    another port). Tests: `npm test` from the root runs JS + Python.
  - Backend/app version check: `/health` returns `api_version` (`API_VERSION` in
    `backend/herbie/api.py`); the app needs `REQUIRED_API_VERSION` (`app/src/backend.js`).
    Bump both when the app starts depending on new backend behaviour; a test keeps them
    equal. A too-old backend is reported, never silently used.
  - A disabled control must say why. Start shows its reason under the button
    (`startBlockedReason` in `view.js`): backend unreachable / out of date / live
    connection failing / connecting / working. The client reports why it's disconnected
    on the first failure too, not only after a drop (`connection` event has `problem`).
  - `HERBIE_CAPTURE=out.png` (+ optional `HERBIE_CAPTURE_SCRIPT`) screenshots the window
    and quits, for checking UI changes. It never grabs the keyboard or the hotkey.
    Test windows are always-on-top and clickable, so use a scratch backend
    (`HERBIE_DB`, `herbie serve --port`, `HERBIE_URL`) and never your real one.

## Herbie's personality
Eager, upbeat lab-assistant robot. Short sentences, light humor, never guilt-trippy.
1–2 lines max.

## Conventions
- Python: type hints, `ruff`, `pytest`, `uv` for deps.
- Tests for logic: session time math (pauses, Pomodoro, crash recovery, sessions
  crossing midnight), streaks, router, tool calls (mocked LLM; tests never need Ollama).
- Small commits per feature. Update this file when the architecture changes.
- Ask me before adding heavy dependencies.