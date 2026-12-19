// `npm run dev`: start the backend (unless one is already up), then the app.
// Quitting the app stops the backend we started; Ctrl+C stops both.
// HERBIE_PORT picks another port (default 8765), e.g. to run a second copy for testing.

import { spawn, spawnSync } from 'node:child_process';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

import electronPath from 'electron';

import { probeHealth, REQUIRED_API_VERSION } from '../src/backend.js';

const APP_DIR = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const BACKEND_DIR = path.resolve(APP_DIR, '..', 'backend');
const PORT = process.env.HERBIE_PORT ?? '8765';
const BASE_URL = `http://127.0.0.1:${PORT}`;

const log = (msg) => console.log(`[herbie] ${msg}`);
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

const healthy = async () => (await probeHealth(BASE_URL, fetch, 1000)).up;

/** PIDs listening on the port, for telling the user what to stop. */
function listeningPids() {
  const out = spawnSync('lsof', ['-nP', `-iTCP:${PORT}`, '-sTCP:LISTEN', '-t'], {
    encoding: 'utf8',
  });
  return (out.stdout ?? '').split('\n').filter(Boolean);
}

// `herbie-down` reads this to find us (only for the default port, so a test copy on another
// port never overwrites the real one).
const PID_FILE = path.join(os.homedir(), '.herbie', 'dev.pid');
if (PORT === '8765') {
  fs.mkdirSync(path.dirname(PID_FILE), { recursive: true });
  fs.writeFileSync(PID_FILE, String(process.pid));
  process.on('exit', () => fs.rmSync(PID_FILE, { force: true }));
}

let backend = null;
let app = null;

function shutdown(code = 0) {
  app?.kill('SIGTERM');
  if (backend && backend.exitCode === null) {
    backend.kill('SIGTERM'); // uvicorn shuts down cleanly and saves a last heartbeat
    backend.once('exit', () => process.exit(code));
    setTimeout(() => process.exit(code), 5000).unref();
  } else {
    process.exit(code);
  }
}

process.on('SIGINT', () => shutdown(0));
process.on('SIGTERM', () => shutdown(0));

async function main() {
  const existing = await probeHealth(BASE_URL, fetch, 1000);
  if (existing.up && existing.apiVersion < REQUIRED_API_VERSION) {
    // Reusing it would leave the app with no live connection and a dead Start button.
    const pids = listeningPids();
    log(`A backend is already running on 127.0.0.1:${PORT}, but it's out of date`);
    log(
      `(API v${existing.apiVersion}; this app needs v${REQUIRED_API_VERSION}). It was started before the latest update.`,
    );
    log(
      pids.length
        ? `Stop it, then run this again:  kill ${pids.join(' ')}`
        : 'Stop it, then run this again.',
    );
    process.exit(1);
  } else if (existing.up) {
    log(`Backend already running on 127.0.0.1:${PORT}, using it.`);
  } else {
    log('Syncing backend dependencies…');
    const sync = spawnSync('uv', ['sync', '--quiet'], { cwd: BACKEND_DIR, stdio: 'inherit' });
    if (sync.error || sync.status !== 0) {
      log(sync.error ? `Couldn't run uv: ${sync.error.message}` : 'uv sync failed.');
      process.exit(1);
    }
    log('Starting backend…');
    // Run the venv's entry point directly (not via `uv run`) so signals reach uvicorn.
    backend = spawn(path.join(BACKEND_DIR, '.venv', 'bin', 'herbie'), ['serve', '--port', PORT], {
      cwd: BACKEND_DIR,
      stdio: 'inherit',
    });
    backend.on('exit', (code) => {
      if (app === null || app.exitCode === null) {
        log(`Backend exited (code ${code}).`);
        shutdown(code ?? 1);
      }
    });
    let up = false;
    for (let i = 0; i < 60 && !up && backend.exitCode === null; i++) {
      await sleep(250);
      up = await healthy();
    }
    if (!up) {
      if (backend.exitCode === null) {
        log('Backend did not come up.');
        shutdown(1);
      }
      return; // the backend's exit handler is already shutting down
    }
  }

  log('Starting app…');
  app = spawn(electronPath, ['.'], {
    cwd: APP_DIR,
    stdio: 'inherit',
    env: { ...process.env, HERBIE_URL: BASE_URL },
  });
  app.on('exit', () => {
    log('App closed.');
    shutdown(0);
  });
}

await main();
