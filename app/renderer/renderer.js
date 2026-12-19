// Renderer: draws Herbie, the ring, the bubble and the panel from backend events.
// All backend access goes through window.herbie (preload) → main process.

import {
  artState,
  formatClock,
  isResting,
  lines,
  modeLabel,
  startBlockedReason,
  ringFor,
  roamAllowed,
  fitTrail,
  roamVisuals,
  startRequest,
} from './view.js';
import { createStats } from './stats.js';
import { statLines } from './stats-view.js';
import { createChat } from './chat.js';
import { createTasks } from './tasks.js';
import { enqueueNotice, reminderNotice, taskNotice } from './chat-view.js';

const api = window.herbie;
const $ = (id) => document.getElementById(id);

const el = {
  herbie: $('herbie'),
  art: $('art'),
  ring: $('ring'),
  trail: $('trail'),
  ringProgress: $('ring-progress'),
  ringLabel: $('ring-label'),
  ringCaption: $('ring-caption'),
  bubble: $('bubble'),
  bubbleText: $('bubble-text'),
  bubbleActions: $('bubble-actions'),
  panel: $('panel'),
  form: $('start-form'),
  subject: $('subject'),
  recent: $('recent'),
  minutes: $('minutes'),
  focus: $('focus'),
  brk: $('break'),
  formError: $('form-error'),
  startBtn: $('start-btn'),
  startHint: $('start-hint'),
  sessionView: $('session-view'),
  svMeta: $('sv-meta'),
  svClock: $('sv-clock'),
  svControls: $('sv-controls'),
  svRecover: $('sv-recover'),
  pauseBtn: $('pause-btn'),
  focusTab: $('focus-tab'),
};

const tabPanels = {
  focus: $('focus-tab'),
  stats: $('stats-tab'),
  tasks: $('tasks-tab'),
  chat: $('chat-tab'),
};

const RING_CIRCUMFERENCE = 2 * Math.PI * 32;

const state = {
  skin: null,
  session: null,
  recent: [],
  connected: false,
  problem: null, // why we're not connected: 'unreachable' | 'outdated' | 'stream'
  panelOpen: false,
  tab: 'focus', // 'focus' | 'stats' | 'tasks' | 'chat'
  mode: 'countdown',
  bubble: null, // { text, actions: [{label, primary, run}], kind, until }
  talkUntil: 0,
  celebrateUntil: 0,
  busy: false,
  thinking: false, // waiting for the local model
};

const call = (...args) => api.api(...args);
const stats = createStats({ call, say, hush });
const tasks = createTasks({ call, say });
const chat = createChat({
  call,
  say,
  hush,
  setThinking(on) {
    state.thinking = on;
    render();
  },
  openTab,
  focusWindow: () => api.focus(),
  openPanel: () => togglePanel(true),
  onToggle: () => syncRoam(),
});

// Reminders and due tasks wait here until dismissed, one at a time.
let notices = [];
let activeNotice = null;

let bubbleTimer = null;
let moodTimer = null;

// ------------------------------------------------------------------ rendering

function render() {
  renderHerbie();
  renderRing();
  renderBubble();
  renderPanel();
  syncRoam();
}

// ------------------------------------------------------------------ roaming

const calmMotion = window.matchMedia('(prefers-reduced-motion: reduce)');
let sentAllowed = null;

/** Tell the main process whether it is quiet enough for him to wander. */
let roamEnabled = false;
let wantsWander = false;
let moving = false;

/** While he hovers (roaming on, quiet, not mid-flight) he drifts in a small circle (CSS only). */
function applyWander() {
  el.herbie.classList.toggle('wander', wantsWander && !moving);
}

function syncRoam() {
  const allowed = roamAllowed({
    session: state.session,
    panelOpen: state.panelOpen,
    chatOpen: chat.isOpen(),
    bubble: state.bubble,
    thinking: state.thinking,
    celebrating: Date.now() < state.celebrateUntil,
  });
  wantsWander = allowed && roamEnabled;
  applyWander();
  if (allowed === sentAllowed) return;
  sentAllowed = allowed;
  api.roamAllowed(allowed);
}

/** Lean and trail while he flies; main sends a message per frame, nothing when idle. */
let wasSpinning = false;
api.onRoam((msg) => {
  const { tilt, rot, trail, trailAngle } = roamVisuals(msg, { calm: calmMotion.matches });
  // A spin turns every frame and ends upright: no easing, or it would wind back at the end.
  const spinning = rot !== 0;
  if (spinning || wasSpinning) el.art.style.transition = 'none';
  el.art.style.rotate = tilt || rot ? `${(tilt + rot).toFixed(1)}deg` : '';
  if (!spinning && wasSpinning) requestAnimationFrame(() => (el.art.style.transition = ''));
  wasSpinning = spinning;
  moving = Boolean(msg.moving);
  applyWander();
  el.trail.classList.toggle('hidden', trail === 0);
  if (trail > 0) {
    const box = el.herbie.getBoundingClientRect();
    const wanted = trail + box.width / 2; // the trail starts at his centre
    const width = fitTrail(
      wanted,
      trailAngle,
      { x: box.left + box.width / 2, y: box.top + box.height / 2 },
      { w: window.innerWidth, h: window.innerHeight },
    );
    el.trail.style.width = `${width}px`;
    el.trail.style.transform = `rotate(${trailAngle.toFixed(1)}deg)`;
    el.trail.style.opacity = String(Math.min(1, 0.35 + trail / 140));
  }
  // The window moved under a still mouse, so the page saw no mouse events: main tells us
  // whether the cursor is over him, to keep our idea of click-through in step.
  interactive = Boolean(msg.over);
});

const roamEl = {
  toggle: $('roam-toggle'),
  speeds: [...document.querySelectorAll('#roam-speed button')],
};

function showRoamSettings(settings) {
  roamEnabled = settings.enabled;
  syncRoam();
  roamEl.toggle.checked = settings.enabled;
  for (const b of roamEl.speeds)
    b.setAttribute('aria-checked', String(b.dataset.speed === settings.speed));
}

roamEl.toggle.addEventListener('change', async () => {
  showRoamSettings(await api.roamSet({ enabled: roamEl.toggle.checked }));
});
for (const b of roamEl.speeds) {
  b.addEventListener('click', async () =>
    showRoamSettings(await api.roamSet({ speed: b.dataset.speed })),
  );
}

function renderHerbie() {
  if (!state.skin) return;
  const now = Date.now();
  const celebrating = now < state.celebrateUntil;
  const talking = now < state.talkUntil || state.thinking;
  const art = state.skin.states[artState({ session: state.session, talking, celebrating })];
  if (el.art.getAttribute('src') !== art) el.art.setAttribute('src', art);
  el.herbie.classList.toggle('celebrate', celebrating);
  el.herbie.classList.toggle('sleepy', !celebrating && isResting(state.session));
}

function renderRing() {
  const ring = ringFor(state.session);
  el.ring.classList.toggle('hidden', !ring);
  if (!ring) return;
  el.ring.dataset.tone = ring.tone;
  el.ringProgress.style.strokeDasharray = String(RING_CIRCUMFERENCE);
  el.ringProgress.style.strokeDashoffset = String(RING_CIRCUMFERENCE * (1 - ring.progress));
  el.ringLabel.textContent = ring.label;
  el.ringCaption.textContent = ring.caption;
}

let renderedBubble = null;

function renderBubble() {
  const b = state.bubble;
  el.bubble.classList.toggle('hidden', !b);
  // Rebuild only when the bubble changes: ticks re-render every second, and replacing
  // the buttons under the pointer would swallow clicks.
  if (!b || b === renderedBubble) return;
  renderedBubble = b;
  el.bubbleText.textContent = b.text;
  el.bubble.style.animation = 'none'; // replay the pop animation for a new line
  void el.bubble.offsetWidth;
  el.bubble.style.animation = '';
  el.bubbleActions.replaceChildren(
    ...(b.actions ?? []).map((action) => {
      const button = document.createElement('button');
      button.type = 'button';
      button.textContent = action.label;
      if (action.primary) button.classList.add('primary');
      if (action.danger) button.classList.add('danger');
      button.addEventListener('click', (e) => {
        e.stopPropagation();
        action.run();
      });
      return button;
    }),
  );
}

function renderPanel() {
  el.panel.classList.toggle('hidden', !state.panelOpen);
  if (!state.panelOpen) {
    stats.hide();
    tasks.hide();
    chat.hide();
    return;
  }
  for (const tab of document.querySelectorAll('.tabs button')) {
    tab.setAttribute('aria-selected', String(tab.dataset.tab === state.tab));
  }
  for (const [name, node] of Object.entries(tabPanels)) {
    node.classList.toggle('hidden', state.tab !== name);
  }
  if (state.tab === 'stats') stats.show();
  else stats.hide();
  if (state.tab === 'tasks') tasks.show();
  else tasks.hide();
  if (state.tab === 'chat') chat.show();
  else chat.hide();
  if (state.tab !== 'focus') return;
  const s = state.session;
  el.form.classList.toggle('hidden', Boolean(s));
  el.sessionView.classList.toggle('hidden', !s);

  if (!s) {
    for (const button of document.querySelectorAll('.modes button')) {
      button.setAttribute('aria-checked', String(button.dataset.mode === state.mode));
    }
    for (const row of document.querySelectorAll('.minutes')) {
      row.classList.toggle('hidden', row.dataset.for !== state.mode);
    }
    renderRecent();
    const blocked = startBlockedReason(state);
    el.startBtn.disabled = blocked !== null;
    el.startBtn.title = blocked ?? '';
    el.startHint.textContent = blocked ?? '';
    el.startHint.classList.toggle('problem', !state.connected && state.problem !== null);
    return;
  }

  const interrupted = s.status === 'interrupted';
  el.svMeta.textContent = interrupted ? 'Interrupted, waiting for you' : modeLabel(s);
  const ring = ringFor(s);
  el.svClock.textContent = ring ? ring.label : formatClock(s.focused_seconds);
  el.svControls.classList.toggle('hidden', interrupted);
  el.svRecover.classList.toggle('hidden', !interrupted);
  el.pauseBtn.textContent = s.status === 'paused' ? 'Back to it' : 'Take a break';
  for (const button of el.sessionView.querySelectorAll('button')) button.disabled = state.busy;
}

let renderedRecent = null;

function renderRecent() {
  if (state.recent === renderedRecent) return;
  renderedRecent = state.recent;
  const chips = state.recent.map((subject) => {
    const chip = document.createElement('button');
    chip.type = 'button';
    chip.textContent = subject;
    chip.title = subject;
    chip.addEventListener('click', () => {
      el.subject.value = subject;
      el.subject.focus();
    });
    return chip;
  });
  el.recent.replaceChildren(...chips);
}

// ------------------------------------------------------------------ speech

/** Show a line. Timed lines make Herbie "talk"; sticky ones wait for a click/answer. */
function say(text, { actions = [], kind = 'line', sticky = actions.length > 0, ms } = {}) {
  clearTimeout(bubbleTimer);
  const duration = ms ?? state.skin?.timing.talkMs ?? 4000;
  state.bubble = { text, actions, kind };
  if (!sticky) {
    state.talkUntil = Date.now() + Math.min(duration, 2500);
    bubbleTimer = setTimeout(() => hush(kind), duration);
    scheduleMoodRefresh(Math.min(duration, 2500));
  }
  render();
}

function hush(kind) {
  if (kind && state.bubble?.kind !== kind) return;
  clearTimeout(bubbleTimer);
  state.bubble = null;
  state.talkUntil = 0;
  if (activeNotice) showNotice(); // a reminder waits for its "Got it", whatever else was said
  render();
}

// ------------------------------------------------------------------ reminders

/** Queue a reminder or due task; Herbie floats over to say it. */
function notify(notice) {
  const queue = enqueueNotice(notices, activeNotice, notice);
  if (queue === notices) return;
  notices = queue;
  if (!activeNotice) nextNotice();
}

function nextNotice() {
  activeNotice = notices.shift() ?? null;
  if (!activeNotice) {
    hush('notice');
    api.floatBack();
    return;
  }
  api.floatOver();
  showNotice();
}

function showNotice() {
  const n = activeNotice;
  const actions = [{ label: 'Got it', primary: true, run: nextNotice }];
  if (n.taskId !== null) {
    actions.unshift({
      label: 'Done',
      run: async () => {
        await call('taskDone', { done: true }, { id: n.taskId });
        nextNotice();
      },
    });
  }
  const text = notices.length ? `${n.text} (+${notices.length} more)` : n.text;
  clearTimeout(bubbleTimer);
  state.bubble = { text, actions, kind: 'notice' };
  celebrate();
  render();
}

function celebrate() {
  const ms = state.skin?.timing.celebrateMs ?? 4500;
  state.celebrateUntil = Date.now() + ms;
  scheduleMoodRefresh(ms);
}

function scheduleMoodRefresh(ms) {
  clearTimeout(moodTimer);
  moodTimer = setTimeout(render, ms + 20);
}

function askRecovery(session) {
  say(lines.recovery(session), {
    kind: 'recovery',
    actions: [
      { label: 'Resume', primary: true, run: () => act('recover', { action: 'resume' }) },
      { label: 'Close it', run: () => act('recover', { action: 'close' }) },
    ],
  });
}

// ------------------------------------------------------------------ backend events

function onEvent(event) {
  switch (event.type) {
    case 'connection':
      state.connected = event.connected;
      state.problem = event.problem ?? null;
      if (event.connected) {
        hush('offline');
        chat.loadHistory();
      } else say(lines.offline(state.problem), { kind: 'offline', sticky: true });
      break;

    case 'hello':
      state.session = event.session;
      state.recent = event.recent_subjects ?? [];
      if (event.session?.status === 'interrupted') askRecovery(event.session);
      break;

    case 'tick':
      state.session = event.session;
      if (event.today) stats.live(event.today);
      break;

    case 'session_started':
      state.session = event.session;
      state.panelOpen = false;
      say(lines.start());
      break;

    case 'status':
      state.session = event.session;
      if (event.previous === 'interrupted') {
        hush('recovery');
        say(lines.resumed());
      }
      break;

    case 'pomodoro_phase':
      state.session = event.session;
      say(lines.phase(event.phase, event.cycle));
      break;

    case 'session_ended':
      state.session = null;
      if (state.tab !== 'stats') state.panelOpen = false; // let the celebration show
      hush('recovery');
      celebrate();
      say(lines.summary(event.session), { kind: 'summary', ms: 9000 });
      refreshRecent();
      stats.changed();
      break;

    case 'goal_reached': {
      // One line. If the end-of-session summary is up, add it there instead of
      // replacing it (a session often ends right as the goal is reached).
      const line = statLines.goal(event);
      celebrate();
      if (state.bubble?.kind === 'summary') {
        say(`${state.bubble.text} ${line}`, { kind: 'summary', ms: 9000 });
      } else {
        say(line, { kind: 'goal', ms: 6000 });
      }
      stats.changed();
      break;
    }

    case 'stats_changed':
      stats.changed();
      return;

    case 'reminder':
      notify(reminderNotice(event));
      return;

    case 'task_due':
      notify(taskNotice(event.task));
      tasks.changed();
      return;

    case 'tasks_changed':
      tasks.changed();
      return;

    default:
      return;
  }
  render();
}

async function refreshRecent() {
  const res = await api.api('recent');
  if (res.ok) {
    state.recent = res.data.subjects;
    render();
  }
}

/** Call a backend route; updates arrive as events, so only errors are handled here. */
async function act(route, body) {
  if (state.busy) return;
  state.busy = true;
  render();
  let res;
  try {
    res = await api.api(route, body);
  } catch (err) {
    // A rejected IPC call must not leave the buttons disabled forever.
    console.error(err);
    res = { ok: false, error: 'Something went wrong talking to the backend.' };
  } finally {
    state.busy = false;
  }
  if (!res.ok) {
    if (route === 'start' && state.panelOpen) el.formError.textContent = res.error;
    else say(res.error, { kind: 'error' });
  }
  render();
}

// ------------------------------------------------------------------ input

el.form.addEventListener('submit', (e) => {
  e.preventDefault();
  const req = startRequest({
    subject: el.subject.value,
    mode: state.mode,
    minutes: el.minutes.value,
    focus: el.focus.value,
    brk: el.brk.value,
  });
  el.formError.textContent = req.error ?? '';
  if (req.body) act('start', req.body);
});

for (const button of document.querySelectorAll('.modes button')) {
  button.addEventListener('click', () => {
    state.mode = button.dataset.mode;
    render();
  });
}

el.pauseBtn.addEventListener('click', () =>
  act(state.session?.status === 'paused' ? 'resume' : 'pause'),
);
$('end-btn').addEventListener('click', () => act('end'));
for (const button of el.svRecover.querySelectorAll('button')) {
  button.addEventListener('click', () => act('recover', { action: button.dataset.recover }));
}

el.bubble.addEventListener('click', () => {
  if (!state.bubble?.actions?.length && state.bubble?.kind !== 'offline') hush();
});

for (const tab of document.querySelectorAll('.tabs button')) {
  tab.addEventListener('click', () => {
    state.tab = tab.dataset.tab;
    render();
  });
}

function togglePanel(open = !state.panelOpen) {
  state.panelOpen = open;
  if (open) chat.close();
  el.formError.textContent = '';
  render();
  if (open && !state.session && state.tab === 'focus') {
    setTimeout(() => el.subject.focus(), 0);
    refreshRecent();
  }
}

function openTab(tab) {
  state.tab = tab;
  state.panelOpen = true;
  chat.closeIfEmpty();
  render();
}

/** Clicking Herbie opens the chat box; if the panel is open, it closes that first. */
function onHerbieClick() {
  if (state.panelOpen) togglePanel(false);
  else if (chat.isOpen()) chat.close();
  else chat.open();
  syncRoam();
}

document.addEventListener('keydown', (e) => {
  if (e.key !== 'Escape') return;
  if (chat.isOpen()) chat.close();
  else if (state.panelOpen) togglePanel(false);
});

api.onHotkey(() => {
  chat.open();
  syncRoam();
});
api.onHotkeyFailed((key) =>
  say(`I couldn't grab ${key}; another app has it. Click me to chat instead.`, {
    kind: 'error',
    ms: 8000,
  }),
);

// Click-through: take the mouse only while it's over an interactive element.
let interactive = false;
let dragging = false;

function updateInteractive(target) {
  const over = Boolean(target?.closest?.('[data-interactive]'));
  if (over !== interactive && !dragging) {
    interactive = over;
    api.setInteractive(over);
  }
}

document.addEventListener('mousemove', (e) => updateInteractive(e.target));
document.addEventListener('mouseleave', () => updateInteractive(null));

// Drag by the character; a press without movement is a click.
const DRAG_THRESHOLD = 4;
let press = null;

el.herbie.addEventListener('pointerdown', (e) => {
  if (e.button !== 0) return;
  press = { x: e.screenX, y: e.screenY };
  api.roamStop(); // grabbed him mid-flight: stop right here
  el.herbie.setPointerCapture(e.pointerId);
});

el.herbie.addEventListener('pointermove', (e) => {
  if (!press) return;
  if (!dragging && Math.hypot(e.screenX - press.x, e.screenY - press.y) > DRAG_THRESHOLD) {
    dragging = true;
    api.dragStart(press.x, press.y);
  }
  if (dragging) api.dragMove(e.screenX, e.screenY);
});

function endPress(e, cancelled = false) {
  if (!press) return;
  const wasDrag = dragging;
  press = null;
  dragging = false;
  if (wasDrag) {
    api.dragEnd();
    updateInteractive(document.elementFromPoint(e.clientX, e.clientY));
  } else if (!cancelled) {
    onHerbieClick();
  }
}

el.herbie.addEventListener('pointerup', (e) => endPress(e));
el.herbie.addEventListener('pointercancel', (e) => endPress(e, true));
el.herbie.addEventListener('contextmenu', (e) => {
  e.preventDefault();
  api.contextMenu();
});

// ------------------------------------------------------------------ start

async function init() {
  const skin = await api.skin();
  state.skin = skin;
  const root = document.documentElement.style;
  root.setProperty('--herbie-w', `${skin.width}px`);
  root.setProperty('--herbie-h', `${skin.height}px`);
  root.setProperty('--bob', `${skin.timing.bobSeconds}s`);
  // Preload every state so swaps don't flicker.
  for (const url of new Set(Object.values(skin.states))) new Image().src = url;

  api.onEvent(onEvent);
  api.ready();
  render();
  // How he sits in the window (he's anchored bottom-right), so main can keep him on screen.
  const box = el.herbie.getBoundingClientRect();
  api.herbieRect({
    right: window.innerWidth - box.right,
    bottom: window.innerHeight - box.bottom,
    w: box.width,
    h: box.height,
  });
  showRoamSettings(await api.roamGet());
}

init().catch((err) => {
  console.error(err);
  say(`My skin didn't load: ${err.message}`, { kind: 'error', sticky: true });
});

// Dev hooks for HERBIE_CAPTURE screenshots.
window.__herbie = { state, render, togglePanel, say, chat, tasks, notify, openTab };
