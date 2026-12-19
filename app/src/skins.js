// Skin loading. A skin is a folder app/skins/<name>/ with one image per state plus a
// skin.json. Missing states fall back to idle, so a skin can start with a single image.
//
// skin.json:
// {
//   "name": "Robot",
//   "width": 150, "height": 150,               // display size in px (48-400)
//   "states": { "idle": "idle.svg", ... },     // optional: otherwise found by file name
//   "timing": { "bobSeconds": 3.2, "talkMs": 4000, "celebrateMs": 4500 }
// }

import fs from 'node:fs';
import path from 'node:path';
import { pathToFileURL } from 'node:url';

export const STATES = Object.freeze(['idle', 'focusing', 'talking', 'break', 'celebrating']);
export const EXTENSIONS = Object.freeze(['.svg', '.png', '.webp', '.gif']);
export const DEFAULT_TIMING = Object.freeze({ bobSeconds: 3.2, talkMs: 4000, celebrateMs: 4500 });

const MIN_SIZE = 48;
const MAX_SIZE = 400;

export class SkinError extends Error {}

export function skinDir(skinsRoot, name) {
  if (!/^[a-z0-9][a-z0-9_-]*$/i.test(name)) throw new SkinError(`Bad skin name: ${name}`);
  return path.join(skinsRoot, name);
}

function findStateFile(dir, state) {
  for (const ext of EXTENSIONS) {
    if (fs.existsSync(path.join(dir, state + ext))) return state + ext;
  }
  return null;
}

function resolveStateFile(dir, state, file) {
  if (typeof file !== 'string' || file.length === 0) {
    throw new SkinError(`State "${state}" must name a file.`);
  }
  const full = path.resolve(dir, file);
  if (path.dirname(full) !== path.resolve(dir)) {
    throw new SkinError(`State "${state}" must be a file inside the skin folder: ${file}`);
  }
  if (!EXTENSIONS.includes(path.extname(full).toLowerCase())) {
    throw new SkinError(`State "${state}" must be one of ${EXTENSIONS.join(', ')}: ${file}`);
  }
  if (!fs.existsSync(full)) throw new SkinError(`Missing file for state "${state}": ${file}`);
  return full;
}

function clampSize(value, fallback) {
  const n = Number(value ?? fallback);
  if (!Number.isFinite(n)) return fallback;
  return Math.round(Math.min(MAX_SIZE, Math.max(MIN_SIZE, n)));
}

function positive(value, fallback) {
  const n = Number(value);
  return Number.isFinite(n) && n > 0 ? n : fallback;
}

/** Load and validate a skin folder. Returns plain data safe to send to the renderer. */
export function loadSkin(dir) {
  const manifestPath = path.join(dir, 'skin.json');
  let manifest;
  try {
    manifest = JSON.parse(fs.readFileSync(manifestPath, 'utf8'));
  } catch (e) {
    throw new SkinError(`Can't read ${manifestPath}: ${e.message}`);
  }
  if (manifest === null || typeof manifest !== 'object' || Array.isArray(manifest)) {
    throw new SkinError(`${manifestPath} must be a JSON object.`);
  }

  const declared = manifest.states ?? {};
  for (const state of Object.keys(declared)) {
    if (!STATES.includes(state)) throw new SkinError(`Unknown state "${state}".`);
  }

  const files = {};
  for (const state of STATES) {
    const file = declared[state] ?? findStateFile(dir, state);
    if (file) files[state] = resolveStateFile(dir, state, file);
  }
  if (!files.idle) throw new SkinError(`Skin needs an idle image (idle.svg/png/webp/gif).`);

  const states = {};
  for (const state of STATES) {
    states[state] = pathToFileURL(files[state] ?? files.idle).href;
  }

  const timing = manifest.timing ?? {};
  const width = clampSize(manifest.width, 150);
  return {
    name: String(manifest.name ?? path.basename(dir)),
    width,
    height: clampSize(manifest.height, width),
    states,
    timing: {
      bobSeconds: positive(timing.bobSeconds, DEFAULT_TIMING.bobSeconds),
      talkMs: positive(timing.talkMs, DEFAULT_TIMING.talkMs),
      celebrateMs: positive(timing.celebrateMs, DEFAULT_TIMING.celebrateMs),
    },
  };
}
