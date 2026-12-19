import assert from 'node:assert/strict';
import { test } from 'node:test';

import { floatTarget } from '../src/float.js';

const size = { width: 380, height: 720 };

test('floats to the horizontal middle, lower than centre', () => {
  const area = { x: 0, y: 25, width: 1920, height: 1055 };
  const { x, y } = floatTarget(area, size);
  assert.equal(x, (1920 - 380) / 2);
  assert.equal(y + size.height, 25 + Math.round(1055 * 0.7)); // his feet at 70% down
});

test('never floats off the top of the screen, even on a short display', () => {
  const small = { x: 0, y: 25, width: 1280, height: 600 };
  assert.equal(floatTarget(small, size).y, 25);
});

test('respects a second display with an offset origin', () => {
  const area = { x: 1512, y: 0, width: 1920, height: 1080 };
  const { x } = floatTarget(area, size);
  assert.equal(x, 1512 + (1920 - 380) / 2);
});
