// Electron main process: the floating window, click-through, dragging, backend bridge.

import { app, BrowserWindow, globalShortcut, ipcMain, Menu, screen } from 'electron';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

import { BackendClient } from './src/backend.js';
import { floatTarget } from './src/float.js';
import { loadSkin, skinDir } from './src/skins.js';

const APP_DIR = path.dirname(fileURLToPath(import.meta.url));
const SKIN_NAME = process.env.HERBIE_SKIN ?? 'robot';
const WIN_WIDTH = 380;
const WIN_HEIGHT = 720; // tall enough for the Stats tab; the empty part is click-through
const MARGIN = 16;

let win = null;
let backend = null;
let drag = null;
let home = null; // where Herbie lives while he's floated over for a reminder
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

function savePosition() {
  if (!win) return;
  const [x, y] = win.getPosition();
  try {
    fs.mkdirSync(path.dirname(positionFile()), { recursive: true });
    fs.writeFileSync(positionFile(), JSON.stringify({ x, y }));
  } catch {
    // not worth failing over
  }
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
      await new Promise((r) => setTimeout(r, 800));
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

/** Reminders: Herbie floats to the middle of the screen, then back when dismissed. */
function floatOver() {
  if (!win || drag) return;
  if (!home) {
    const [x, y] = win.getPosition();
    home = { x, y };
  }
  const area = screen.getDisplayMatching(win.getBounds()).workArea;
  const { x, y } = floatTarget(area, { width: WIN_WIDTH, height: WIN_HEIGHT });
  win.setPosition(x, y, true); // animated on macOS
}

function floatBack() {
  if (!win || !home) return;
  win.setPosition(home.x, home.y, true);
  home = null;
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
    if (drag) return; // keep receiving events until the drag ends
    win?.setIgnoreMouseEvents(!on, { forward: true });
  });

  ipcMain.on('drag-start', (_e, point) => {
    if (!win) return;
    home = null; // picked him up: wherever he's put down is home now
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
    savePosition();
  });

  ipcMain.on('context-menu', () => {
    Menu.buildFromTemplate([
      {
        label: 'Reset position',
        click: () => {
          const { x, y } = defaultPosition();
          win?.setPosition(x, y);
          savePosition();
        },
      },
      { type: 'separator' },
      { label: 'Quit Herbie', role: 'quit' },
    ]).popup({ window: win });
  });
}

// ---------------------------------------------------------------- lifecycle

app.whenReady().then(() => {
  // Wait for the app to be ready before creating the client: it uses fetch/WebSocket.
  backend = new BackendClient();
  registerIpc();
  createWindow();
  registerHotkey();
});

app.on('second-instance', () => win?.showInactive());
app.on('window-all-closed', () => app.quit());
app.on('before-quit', () => backend?.stop());
app.on('will-quit', () => globalShortcut.unregisterAll());
