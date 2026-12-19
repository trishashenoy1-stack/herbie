// Electron main process: the floating window, click-through, dragging, backend bridge.

import {
  app,
  BrowserWindow,
  globalShortcut,
  ipcMain,
  Menu,
  screen,
  systemPreferences,
} from 'electron';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

import { BackendClient } from './src/backend.js';
import { floatTarget } from './src/float.js';
import {
  allowedRange,
  boundsFor,
  clampPoint,
  compactHeight,
  TRAIL_ROOM,
  HEADROOM,
  normalizeSettings,
  nextDelayMs,
  originOf,
  SPEEDS,
} from './src/roam.js';
import { Roamer } from './src/roamer.js';
import { loadSkin, skinDir } from './src/skins.js';

const APP_DIR = path.dirname(fileURLToPath(import.meta.url));
const SKIN_NAME = process.env.HERBIE_SKIN ?? 'classic';
const WIN_WIDTH = 380;
const WIN_HEIGHT = 720; // tall enough for the Stats tab; the empty part is click-through
const MARGIN = 16;

let win = null;
let backend = null;
let drag = null;
let roamer = null;
let roamSettings = null;
// How his box sits in the window (from the renderer; he is anchored bottom-right).
let insets = { right: MARGIN, bottom: MARGIN, w: 150, h: 150 };
let hotkeyFailed = false;

// Opens the chat box from anywhere. (Clicking Herbie does the same.)
const HOTKEY = 'CommandOrControl+Shift+H';
const HOTKEY_LABEL = 'Cmd+Shift+H';

if (!app.requestSingleInstanceLock()) {
  app.quit();
}

// ---------------------------------------------------------------- window placement

const positionFile = () => path.join(app.getPath('userData'), 'window.json');

function savedPosition() {
  try {
    const { x, y } = JSON.parse(fs.readFileSync(positionFile(), 'utf8'));
    const area = screen.getDisplayMatching({ x, y, width: WIN_WIDTH, height: WIN_HEIGHT }).workArea;
    const visible =
      x + WIN_WIDTH > area.x + 40 &&
      x < area.x + area.width - 40 &&
      y + WIN_HEIGHT > area.y + 40 &&
      y < area.y + area.height - 40;
    return visible ? { x, y } : null;
  } catch {
    return null;
  }
}

function defaultPosition() {
  const area = screen.getPrimaryDisplay().workArea;
  return {
    x: area.x + area.width - WIN_WIDTH - MARGIN,
    y: area.y + area.height - WIN_HEIGHT - MARGIN,
  };
}

/** Remember where home is (the full-size window's position). */
function saveHome(origin) {
  const { x, y } = boundsFor(origin, { width: WIN_WIDTH, height: WIN_HEIGHT }, insets);
  try {
    fs.mkdirSync(path.dirname(positionFile()), { recursive: true });
    fs.writeFileSync(positionFile(), JSON.stringify({ x, y }));
  } catch {
    // not worth failing over
  }
}

// ---------------------------------------------------------------- roaming

const roamFile = () => path.join(app.getPath('userData'), 'roam.json');

function loadRoamSettings() {
  let saved = null;
  try {
    saved = JSON.parse(fs.readFileSync(roamFile(), 'utf8'));
  } catch {
    // first launch: nothing saved yet
  }
  // macOS "Reduce motion" only decides the default; a saved choice always wins.
  const reduceMotion = Boolean(systemPreferences.getAnimationSettings?.().prefersReducedMotion);
  return normalizeSettings(saved, { reduceMotion });
}

function saveRoamSettings() {
  try {
    fs.mkdirSync(path.dirname(roamFile()), { recursive: true });
    fs.writeFileSync(roamFile(), JSON.stringify(roamSettings));
  } catch {
    // not worth failing over
  }
}

const fullSize = () => ({ width: WIN_WIDTH, height: WIN_HEIGHT });
const homeOrigin = (pos) => originOf({ ...pos, width: WIN_WIDTH, height: WIN_HEIGHT }, insets);
const areaAt = (p) =>
  screen.getDisplayNearestPoint({ x: Math.round(p.x), y: Math.round(p.y) }).workArea;

/** What the roamer needs from Electron. His box is the unit; the window follows him. */
const roamAdapter = {
  getOrigin: () => originOf(win.getBounds(), insets),
  setOrigin(p) {
    const b = win.getBounds();
    const next = boundsFor(p, b, insets);
    win.setPosition(next.x, next.y);
  },
  // Shrink to a strip around him while roaming (macOS won't let a window go above the
  // top of the screen, and the full window is mostly empty space above him), grow back at home.
  setCompact(on) {
    const origin = originOf(win.getBounds(), insets);
    const height = on ? compactHeight(insets, insets.bottom) : WIN_HEIGHT;
    // Wider to the left while roaming, so a long speed trail has room behind him.
    const width = on ? WIN_WIDTH + TRAIL_ROOM : WIN_WIDTH;
    win.setBounds(boundsFor(origin, { width, height }, insets));
  },
  area: () => areaAt(originOf(win.getBounds(), insets)),
  cursor: () => screen.getCursorScreenPoint(),
  send: (msg) => send('roam', msg),
  clickThrough: (over) => win?.setIgnoreMouseEvents(!over, { forward: true }),
  // At home the full window must fit below the top of the screen.
  clampHome(p) {
    const size = { w: insets.w, h: insets.h };
    const top = WIN_HEIGHT - insets.bottom - insets.h;
    const range = allowedRange(areaAt(p), size, { margin: 0, headroom: top });
    return clampPoint(range, p);
  },
};

/** ~60 fps while he is flying; no timer at all otherwise. */
const frames = {
  timer: null,
  fn: null,
  start(fn) {
    this.fn = fn;
    this.timer ??= setInterval(() => this.fn?.(), 1000 / 60);
  },
  stop() {
    clearInterval(this.timer);
    this.timer = null;
  },
};

function createRoamer() {
  roamSettings = loadRoamSettings();
  const pos = savedPosition() ?? defaultPosition();
  roamer = new Roamer({
    adapter: roamAdapter,
    size: () => ({ w: insets.w, h: insets.h }),
    schedule: (fn, ms) => {
      const t = setTimeout(fn, ms);
      return () => clearTimeout(t);
    },
    frames,
    now: () => performance.now(),
    home: homeOrigin(pos),
    settings: roamSettings,
    onHomeChange: saveHome,
    // HERBIE_ROAM_FAST=1: a trip every 2-4 s, to watch it without waiting a minute.
    delay: process.env.HERBIE_ROAM_FAST ? (rng) => 2000 + rng() * 2000 : nextDelayMs,
  });
}

/** Dev aid (HERBIE_ROAM_LOG=1): one line per change in position, to check real behaviour. */
function logRoaming() {
  let last = '';
  setInterval(() => {
    if (!win || win.isDestroyed()) return;
    const b = win.getBounds();
    const o = originOf(b, insets);
    const line = JSON.stringify({ o, h: b.height, compact: roamer.compact, flying: roamer.flying });
    if (line === last) return;
    last = line;
    const a = areaAt(o);
    console.log(
      'ROAM',
      JSON.stringify({ ...JSON.parse(line), area: [a.x, a.y, a.width, a.height] }),
    );
  }, 100);
}

// ---------------------------------------------------------------- window

function createWindow() {
  const { x, y } = savedPosition() ?? defaultPosition();
  win = new BrowserWindow({
    x,
    y,
    width: WIN_WIDTH,
    height: WIN_HEIGHT,
    transparent: true,
    frame: false,
    hasShadow: false,
    resizable: false,
    maximizable: false,
    fullscreenable: false,
    skipTaskbar: true,
    alwaysOnTop: true,
    show: false,
    backgroundColor: '#00000000',
    webPreferences: {
      preload: path.join(APP_DIR, 'preload.cjs'),
      contextIsolation: true,
      sandbox: true,
      nodeIntegration: false,
    },
  });
  win.setAlwaysOnTop(true, 'floating');
  win.setVisibleOnAllWorkspaces(true, { visibleOnFullScreen: true });
  // Click-through by default; the renderer turns it off while the pointer is over
  // Herbie or a panel. `forward` keeps mousemove events coming so it can tell.
  win.setIgnoreMouseEvents(true, { forward: true });

  win.webContents.setWindowOpenHandler(() => ({ action: 'deny' }));
  win.webContents.on('will-navigate', (e) => e.preventDefault());

  win.once('ready-to-show', () => win.showInactive());
  win.on('closed', () => {
    win = null;
  });
  win.loadFile(path.join(APP_DIR, 'renderer', 'index.html'));

  if (process.env.HERBIE_CAPTURE) captureAndQuit(process.env.HERBIE_CAPTURE);
}

// Dev aid: HERBIE_CAPTURE=out.png saves a screenshot of the window, then quits.
// HERBIE_CAPTURE_SCRIPT runs a line of JS in the page first (e.g. to open the panel).
function captureAndQuit(file) {
  win.webContents.once('did-finish-load', async () => {
    await new Promise((r) => setTimeout(r, 1500));
    if (process.env.HERBIE_CAPTURE_SCRIPT) {
      await win.webContents.executeJavaScript(process.env.HERBIE_CAPTURE_SCRIPT);
      await new Promise((r) => setTimeout(r, Number(process.env.HERBIE_CAPTURE_AFTER_MS ?? 800)));
    }
    const image = await win.webContents.capturePage();
    fs.writeFileSync(file, image.toPNG());
    app.quit();
  });
}

function send(channel, payload) {
  if (win && !win.isDestroyed()) win.webContents.send(channel, payload);
}

// ---------------------------------------------------------------- focus, hotkey, float

/** Take keyboard focus (the window is shown without it so it never steals focus on launch). */
function focusWindow() {
  if (!win || process.env.HERBIE_CAPTURE) return; // screenshot runs must not grab the keyboard
  app.focus({ steal: true });
  win.show();
  win.focus();
  win.setIgnoreMouseEvents(false);
}

function registerHotkey() {
  // Screenshots and tests shouldn't grab a global shortcut.
  if (process.env.HERBIE_CAPTURE) return;
  let ok = false;
  try {
    ok = globalShortcut.register(HOTKEY, () => {
      focusWindow();
      send('hotkey');
    });
  } catch {
    ok = false;
  }
  hotkeyFailed = !ok;
  console.log(ok ? `Hotkey ${HOTKEY_LABEL} ready.` : `Couldn't register ${HOTKEY_LABEL}.`);
}

/** Reminders: he flies home, then to the middle of the screen; back when dismissed. */
function floatOver() {
  if (!win || drag || !roamer) return;
  const area = areaAt(roamAdapter.getOrigin());
  const { x, y } = floatTarget(area, { width: WIN_WIDTH, height: WIN_HEIGHT });
  roamer.floatOver(originOf({ x, y, width: WIN_WIDTH, height: WIN_HEIGHT }, insets));
}

function floatBack() {
  roamer?.floatBack();
}

// ---------------------------------------------------------------- IPC

function registerIpc() {
  ipcMain.handle('skin', () => loadSkin(skinDir(path.join(APP_DIR, 'skins'), SKIN_NAME)));

  ipcMain.handle('api', (_e, name, body, params) => backend.call(name, body, params));

  ipcMain.on('focus', focusWindow);

  ipcMain.on('float', (_e, over) => (over ? floatOver() : floatBack()));

  ipcMain.on('ready', () => {
    if (hotkeyFailed) send('hotkey-failed', HOTKEY_LABEL);
    // (Re)connect once the page is listening, so it always gets a fresh hello.
    backend?.stop();
    backend = new BackendClient({ onEvent: (event) => send('backend-event', event) });
    backend.connect();
  });

  ipcMain.on('interactive', (_e, on) => {
    if (drag || roamer?.flying) return; // the drag, or the flight, is deciding click-through
    win?.setIgnoreMouseEvents(!on, { forward: true });
  });

  // -- roaming
  ipcMain.on('herbie-rect', (_e, r) => {
    const sane = [r?.right, r?.bottom, r?.w, r?.h].every(
      (n) => Number.isFinite(n) && n >= 0 && n < 2000,
    );
    if (!sane || !win) return;
    const atHome = roamer && !roamer.flying && !roamer.compact && roamer.atHome();
    insets = { right: r.right, bottom: r.bottom, w: r.w, h: r.h };
    if (process.env.HERBIE_ROAM_LOG) console.log('RECT', JSON.stringify(insets));
    // The measured layout replaces the startup guess; if he is at home he stays right there.
    if (atHome) roamer.home = roamAdapter.getOrigin();
  });
  ipcMain.on('roam-allowed', (_e, allowed) => roamer?.setAllowed(Boolean(allowed)));
  ipcMain.on('roam-stop', () => roamer?.stop());
  ipcMain.handle('roam-get', () => ({ ...roamSettings, speeds: Object.keys(SPEEDS) }));
  ipcMain.handle('roam-set', (_e, patch) => {
    const next = normalizeSettings({ ...roamSettings, ...patch });
    roamSettings = next;
    saveRoamSettings();
    roamer?.configure(next);
    return { ...next, speeds: Object.keys(SPEEDS) };
  });

  ipcMain.on('drag-start', (_e, point) => {
    if (!win) return;
    roamer?.dragStarted(); // picked him up: wherever he's put down is home now
    const [wx, wy] = win.getPosition();
    drag = { sx: point.x, sy: point.y, wx, wy };
    win.setIgnoreMouseEvents(false);
  });

  ipcMain.on('drag-move', (_e, point) => {
    if (!win || !drag) return;
    win.setPosition(
      Math.round(drag.wx + point.x - drag.sx),
      Math.round(drag.wy + point.y - drag.sy),
    );
  });

  ipcMain.on('drag-end', () => {
    drag = null;
    roamer?.dragEnded();
  });

  ipcMain.on('context-menu', () => {
    Menu.buildFromTemplate([
      {
        label: 'Reset position',
        click: () => {
          roamer?.moveHome(homeOrigin(defaultPosition()));
        },
      },
      { type: 'separator' },
      { label: 'Quit H.E.R.B.I.E.', role: 'quit' },
    ]).popup({ window: win });
  });
}

// ---------------------------------------------------------------- lifecycle

app.whenReady().then(() => {
  // Wait for the app to be ready before creating the client: it uses fetch/WebSocket.
  backend = new BackendClient();
  registerIpc();
  createWindow();
  createRoamer();
  registerHotkey();
  if (process.env.HERBIE_ROAM_LOG) logRoaming(); // dev aid: print where he is, 10x a second
});

app.on('second-instance', () => win?.showInactive());
app.on('window-all-closed', () => app.quit());
app.on('before-quit', () => {
  backend?.stop();
  frames.stop();
});
app.on('will-quit', () => globalShortcut.unregisterAll());
