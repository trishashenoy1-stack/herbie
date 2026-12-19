// `npm run dev`: start the backend (unless one is already up), then the app.
// Quitting the app stops the backend we started; Ctrl+C stops both.
// HERBIE_PORT picks another port (default 8765), e.g. to run a second copy for testing.

import { spawn, spawnSync } from 'node:child_process';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

import electronPath from 'electron';

const APP_DIR = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const BACKEND_DIR = path.resolve(APP_DIR, '..', 'backend');
const PORT = process.env.HERBIE_PORT ?? '8765';
const BASE_URL = `http://127.0.0.1:${PORT}`;
const HEALTH_URL = `${BASE_URL}/health`;

const log = (msg) => console.log(`[herbie] ${msg}`);
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

async function healthy() {
  try {
    const res = await fetch(HEALTH_URL, { signal: AbortSignal.timeout(1000) });
    return res.ok;
  } catch {
    return false;
  }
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
  if (await healthy()) {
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
