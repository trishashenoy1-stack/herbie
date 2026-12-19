import assert from 'node:assert/strict';
import { test } from 'node:test';

import {
  allowedRange,
  AVOID_RADIUS,
  buildPath,
  clampPoint,
  distance,
  distanceToBox,
  easeInOutCubic,
  fleeTarget,
  flightDuration,
  HEADROOM,
  MARGIN,
  nextDelayMs,
  normalizeSettings,
  pickKind,
  pickTarget,
  pickZipTarget,
  SPEEDS,
  tiltDegrees,
  trailLength,
} from '../src/roam.js';

const area = { x: 0, y: 33, width: 1470, height: 838 }; // below the menu bar, above the dock
const size = { w: 150, h: 150 };
const range = allowedRange(area, size);

/** A deterministic random generator (mulberry32). */
function seeded(seed) {
  let a = seed;
  return () => {
    a = (a + 0x6d2b79f5) | 0;
    let t = Math.imul(a ^ (a >>> 15), 1 | a);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

const inside = (p) =>
  p.x >= area.x + MARGIN &&
  p.y >= area.y + MARGIN &&
  p.x + size.w <= area.x + area.width - MARGIN &&
  p.y + size.h <= area.y + area.height - MARGIN;

test('the range keeps his whole box inside the usable screen, clear of menu bar and dock', () => {
  assert.equal(range.minX, MARGIN);
  assert.equal(range.minY, area.y + HEADROOM);
  assert.equal(range.maxX, area.x + area.width - size.w - MARGIN);
  assert.equal(range.maxY, area.y + area.height - size.h - MARGIN);
  assert.ok(inside({ x: range.minX, y: range.minY }));
  assert.ok(inside({ x: range.maxX, y: range.maxY }));
});

test('a tiny screen collapses the range instead of inverting it', () => {
  const r = allowedRange({ x: 0, y: 0, width: 100, height: 100 }, size);
  assert.ok(r.maxX >= r.minX && r.maxY >= r.minY);
});

test('clampPoint pulls points back inside', () => {
  assert.deepEqual(clampPoint(range, { x: -999, y: 99999 }), { x: range.minX, y: range.maxY });
});

test('every random target is inside the screen, far enough away, and clear of the cursor', () => {
  const rng = seeded(1);
  const from = { x: 600, y: 400 };
  for (let i = 0; i < 500; i++) {
    const cursor = { x: rng() * area.width, y: area.y + rng() * area.height };
    const p = pickTarget({ range, size, from, cursor, rng });
    assert.ok(inside(p), `outside: ${JSON.stringify(p)}`);
    assert.ok(distance(p, from) >= 180 || distanceToBox(cursor, p, size) >= AVOID_RADIUS);
    assert.ok(distanceToBox(cursor, p, size) >= AVOID_RADIUS, 'landed near the cursor');
  }
});

test('he never parks on the cursor, even with it in the middle of a small screen', () => {
  const small = allowedRange({ x: 0, y: 0, width: 500, height: 420 }, size);
  const rng = seeded(7);
  const cursor = { x: 250, y: 210 };
  for (let i = 0; i < 200; i++) {
    const p = pickTarget({ range: small, size, from: { x: 12, y: 60 }, cursor, rng });
    assert.ok(distanceToBox(cursor, p, size) >= AVOID_RADIUS, JSON.stringify(p));
  }
});

test('with no usable random spot he falls back to the corner farthest from the cursor', () => {
  const tiny = { minX: 0, minY: 0, maxX: 10, maxY: 10 };
  const p = pickTarget({
    range: tiny,
    size,
    from: { x: 0, y: 0 },
    cursor: { x: 0, y: 0 },
    rng: seeded(3),
  });
  assert.deepEqual(p, { x: 10, y: 10 });
});

test('zips cross to the far side of the screen', () => {
  const rng = seeded(4);
  const mid = (range.minX + range.maxX) / 2;
  for (let i = 0; i < 100; i++) {
    const left = pickZipTarget({ range, size, from: { x: range.minX, y: 300 }, cursor: null, rng });
    assert.ok(left.x > mid);
    const right = pickZipTarget({
      range,
      size,
      from: { x: range.maxX, y: 300 },
      cursor: null,
      rng,
    });
    assert.ok(right.x < mid);
    assert.ok(inside(left) && inside(right));
  }
});

test('drifting away from the cursor moves him away, inside the screen', () => {
  const rng = seeded(5);
  const from = { x: 700, y: 400 };
  const cursor = { x: 690, y: 390 }; // right on top of him
  for (let i = 0; i < 100; i++) {
    const p = fleeTarget({ range, size, from, cursor, rng });
    assert.ok(inside(p));
    assert.ok(distanceToBox(cursor, p, size) >= AVOID_RADIUS);
  }
});

test('fleeing from a cursor pinned against a corner still ends up clear of it', () => {
  const from = { x: range.maxX, y: range.maxY };
  const cursor = { x: range.maxX + 75, y: range.maxY + 75 };
  const p = fleeTarget({ range, size, from, cursor, rng: seeded(9) });
  assert.ok(distanceToBox(cursor, p, size) >= AVOID_RADIUS);
  assert.ok(inside(p));
});

test('roam delays are 20-60 seconds', () => {
  const rng = seeded(11);
  const delays = Array.from({ length: 1000 }, () => nextDelayMs(rng));
  assert.ok(Math.min(...delays) >= 20_000 && Math.max(...delays) <= 60_000);
  assert.ok(Math.max(...delays) - Math.min(...delays) > 30_000, 'delays should vary');
  assert.equal(
    nextDelayMs(() => 0),
    20_000,
  );
  assert.equal(
    nextDelayMs(() => 0.999999),
    60_000,
  );
});

test('most flights are glides, with the occasional loop or zip', () => {
  const rng = seeded(13);
  const counts = { glide: 0, loop: 0, zip: 0 };
  for (let i = 0; i < 5000; i++) counts[pickKind(rng)]++;
  assert.ok(counts.glide > 3000 && counts.loop > 300 && counts.zip > 300, JSON.stringify(counts));
});

test('a glide path is a straight line from start to end', () => {
  const path = buildPath('glide', { x: 0, y: 0 }, { x: 100, y: 50 });
  assert.equal(path.length, distance({ x: 0, y: 0 }, { x: 100, y: 50 }));
  assert.deepEqual(path.at(0), { x: 0, y: 0 });
  assert.deepEqual(path.at(1), { x: 100, y: 50 });
  assert.deepEqual(path.at(0.5), { x: 50, y: 25 });
});

test('a loop starts and ends in the right places and really circles back on itself', () => {
  const from = { x: 100, y: 400 };
  const to = { x: 900, y: 400 };
  const path = buildPath('loop', from, to);
  const start = path.at(0);
  const end = path.at(1);
  assert.ok(distance(start, from) < 1e-6 && distance(end, to) < 1e-6);
  assert.ok(path.length > distance(from, to)); // the circle adds distance
  // The loop crosses its own entry point: the path returns to where the circle began.
  const pre = (distance(from, to) * 0.4) / path.length;
  const entry = path.at(pre);
  const after = path.at(pre + (2 * Math.PI * 56) / path.length);
  assert.ok(distance(entry, after) < 1, 'one full circle returns to the entry point');
  // Half way round the circle he is a full diameter off the line.
  const half = path.at(pre + (Math.PI * 56) / path.length);
  assert.ok(Math.abs(Math.abs(half.y - 400) - 112) < 1, `${half.y}`);
});

test('a loop on a very short hop falls back to a plain glide', () => {
  const path = buildPath('loop', { x: 0, y: 0 }, { x: 50, y: 0 });
  assert.equal(path.length, 50);
});

test('easing starts and ends gently', () => {
  assert.equal(easeInOutCubic(0), 0);
  assert.equal(easeInOutCubic(1), 1);
  assert.ok(easeInOutCubic(0.1) < 0.1 && easeInOutCubic(0.9) > 0.9);
  assert.equal(easeInOutCubic(0.5), 0.5);
});

test('speed settings: zoomy is faster than normal is faster than chill', () => {
  const d = (speed) => flightDuration('glide', 1000, speed);
  assert.ok(d('zoomy') < d('normal') && d('normal') < d('chill'));
  assert.ok(SPEEDS.chill.pxPerSec < SPEEDS.normal.pxPerSec);
  assert.equal(flightDuration('glide', 1000, 'bogus'), d('normal'));
});

test('zips are quick, drifting is slow, going home is brisk whatever the setting', () => {
  assert.ok(flightDuration('zip', 1200, 'normal') <= 900);
  assert.ok(flightDuration('zip', 1200, 'chill') < flightDuration('glide', 1200, 'chill'));
  assert.ok(flightDuration('flee', 200, 'normal') > flightDuration('glide', 200, 'normal'));
  assert.equal(flightDuration('home', 900, 'chill'), flightDuration('home', 900, 'zoomy'));
  assert.ok(flightDuration('home', 5000, 'chill') <= 900);
});

test('he leans into the direction of travel, a little', () => {
  assert.ok(tiltDegrees(500) > 0);
  assert.ok(tiltDegrees(-500) < 0);
  assert.equal(tiltDegrees(0), 0);
  assert.ok(Math.abs(tiltDegrees(99999)) <= 16);
});

test('no trail when still, a longer one when faster, never huge', () => {
  assert.equal(trailLength(0), 0);
  assert.equal(trailLength(60), 0);
  assert.ok(trailLength(600) > trailLength(200));
  assert.ok(trailLength(99999) <= 110);
});

test('settings: saved values win; Reduce motion only changes the default', () => {
  assert.deepEqual(normalizeSettings(null, { reduceMotion: true }), {
    enabled: false,
    speed: 'normal',
  });
  assert.deepEqual(normalizeSettings(null, { reduceMotion: false }), {
    enabled: true,
    speed: 'normal',
  });
  assert.deepEqual(normalizeSettings({ enabled: true, speed: 'zoomy' }, { reduceMotion: true }), {
    enabled: true,
    speed: 'zoomy',
  });
  assert.deepEqual(normalizeSettings({ enabled: 'yes', speed: 'warp' }, { reduceMotion: false }), {
    enabled: true,
    speed: 'normal',
  });
});

import { boundsFor, compactHeight, originOf } from '../src/roam.js';

test('his box and the window convert both ways, in the full and the compact window', () => {
  const insets = { right: 16, bottom: 16, w: 150, h: 150 };
  const origin = { x: 900, y: 500 };
  const full = boundsFor(origin, { width: 380, height: 720 }, insets);
  const compactSize = { width: 380, height: compactHeight({ w: 150, h: 150 }, 16) };
  const compact = boundsFor(origin, compactSize, insets);
  assert.deepEqual(originOf(full, insets), origin);
  assert.deepEqual(originOf(compact, insets), origin);
  // Shrinking the window keeps him exactly where he is: same left, same bottom edge.
  assert.equal(full.x, compact.x);
  assert.equal(full.y + full.height, compact.y + compact.height);
  // ...and the compact window only has HEADROOM above his head.
  assert.equal(origin.y - compact.y, HEADROOM);
});
