import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { test } from 'node:test';
import { fileURLToPath } from 'node:url';

import { loadSkin, SkinError, skinDir, STATES } from '../src/skins.js';

const SKINS = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..', 'skins');

function tempSkin(files) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'herbie-skin-'));
  for (const [name, content] of Object.entries(files)) {
    fs.writeFileSync(
      path.join(dir, name),
      typeof content === 'string' ? content : JSON.stringify(content),
    );
  }
  return dir;
}

for (const name of ['robot', 'classic']) {
  test(`the shipped ${name} skin has every state`, () => {
    const skin = loadSkin(skinDir(SKINS, name));
    assert.equal(skin.width, 150);
    for (const state of STATES) {
      assert.match(skin.states[state], new RegExp(`^file://.*/${name}/${state}\\.svg$`));
    }
  });
}

test('states are discovered by file name, missing ones fall back to idle', () => {
  const dir = tempSkin({ 'skin.json': { width: 120 }, 'idle.png': 'x', 'break.gif': 'x' });
  const skin = loadSkin(dir);
  assert.match(skin.states.break, /break\.gif$/);
  assert.equal(skin.states.focusing, skin.states.idle);
  assert.equal(skin.height, 120); // defaults to width
  assert.deepEqual(skin.timing, { bobSeconds: 3.2, talkMs: 4000, celebrateMs: 4500 });
});

test('animated webp works too', () => {
  const dir = tempSkin({ 'skin.json': {}, 'idle.webp': 'x' });
  assert.match(loadSkin(dir).states.idle, /idle\.webp$/);
});

test('an idle image is required', () => {
  const dir = tempSkin({ 'skin.json': {}, 'focusing.svg': '<svg/>' });
  assert.throws(() => loadSkin(dir), SkinError);
});

test('files must stay inside the skin folder', () => {
  const dir = tempSkin({ 'skin.json': { states: { idle: '../evil.svg' } } });
  assert.throws(() => loadSkin(dir), /inside the skin folder/);
});

test('only image formats are allowed', () => {
  const dir = tempSkin({ 'skin.json': { states: { idle: 'idle.html' } }, 'idle.html': 'x' });
  assert.throws(() => loadSkin(dir), /must be one of/);
});

test('unknown states and broken json are errors', () => {
  assert.throws(
    () => loadSkin(tempSkin({ 'skin.json': { states: { dancing: 'a.svg' } } })),
    /Unknown state/,
  );
  assert.throws(() => loadSkin(tempSkin({ 'skin.json': '{nope' })), SkinError);
});

test('size is clamped and timing falls back on bad values', () => {
  const dir = tempSkin({
    'skin.json': { width: 5000, height: 'big', timing: { talkMs: -1 } },
    'idle.svg': '<svg/>',
  });
  const skin = loadSkin(dir);
  assert.equal(skin.width, 400);
  assert.equal(skin.height, 400); // bad height falls back to width
  assert.equal(skin.timing.talkMs, 4000);
});

test('skin names cannot walk out of the skins folder', () => {
  assert.throws(() => skinDir(SKINS, '../secrets'), /Bad skin name/);
});
