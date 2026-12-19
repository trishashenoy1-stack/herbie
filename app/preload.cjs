// The renderer's only bridge to the main process. Keep this surface small.
const { contextBridge, ipcRenderer } = require('electron');

contextBridge.exposeInMainWorld('herbie', {
  skin: () => ipcRenderer.invoke('skin'),
  api: (name, body, params) => ipcRenderer.invoke('api', name, body, params),
  ready: () => ipcRenderer.send('ready'),
  onEvent: (callback) => {
    ipcRenderer.on('backend-event', (_e, event) => callback(event));
  },
  setInteractive: (on) => ipcRenderer.send('interactive', Boolean(on)),
  dragStart: (x, y) => ipcRenderer.send('drag-start', { x, y }),
  dragMove: (x, y) => ipcRenderer.send('drag-move', { x, y }),
  dragEnd: () => ipcRenderer.send('drag-end'),
  contextMenu: () => ipcRenderer.send('context-menu'),
  focus: () => ipcRenderer.send('focus'),
  // roaming: the renderer says when it's quiet, and draws the tilt and trail
  roamAllowed: (allowed) => ipcRenderer.send('roam-allowed', Boolean(allowed)),
  roamStop: () => ipcRenderer.send('roam-stop'),
  roamGet: () => ipcRenderer.invoke('roam-get'),
  roamSet: (patch) => ipcRenderer.invoke('roam-set', patch),
  herbieRect: (rect) => ipcRenderer.send('herbie-rect', rect),
  onRoam: (callback) => {
    ipcRenderer.on('roam', (_e, msg) => callback(msg));
  },
  floatOver: () => ipcRenderer.send('float', true),
  floatBack: () => ipcRenderer.send('float', false),
  onHotkey: (callback) => {
    ipcRenderer.on('hotkey', () => callback());
  },
  onHotkeyFailed: (callback) => {
    ipcRenderer.on('hotkey-failed', (_e, key) => callback(String(key)));
  },
});
