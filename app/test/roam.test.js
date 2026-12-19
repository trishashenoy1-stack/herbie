import assert from 'node:assert/strict';
import { test } from 'node:test';

import {
  allowedRange,
  AVOID_RADIUS,
  buildPath,
  buildBurst,
  buildZigzag,
  clampPoint,
  distance,
  distanceToBox,
  easeInOutCubic,
  easeSnap,
  fleeTarget,
  flightDuration,
  HEADROOM,
  KINDS,
  MARGIN,
  nextDelayMs,
  normalizeSettings,
  pickKind,
  pickTarget,
  pickZipTarget,
  planFlight,
  spinDegrees,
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

test('roam delays are 5-15 seconds', () => {
  const rng = seeded(11);
  const delays = Array.from({ length: 1000 }, () => nextDelayMs(rng));
  assert.ok(Math.min(...delays) >= 5_000 && Math.max(...delays) <= 15_000);
  assert.ok(Math.max(...delays) - Math.min(...delays) > 7_000, 'delays should vary');
  assert.equal(
    nextDelayMs(() => 0),
    5_000,
  );
  assert.equal(
    nextDelayMs(() => 0.999999),
    15_000,
  );
});

function kindCounts(speed, n = 6000) {
  const rng = seeded(13);
  const counts = Object.fromEntries(KINDS.map((k) => [k, 0]));
  let previous = null;
  for (let i = 0; i < n; i++) {
    const kind = pickKind(rng, speed, previous);
    assert.ok(kind in counts, kind);
    assert.ok(kind === 'glide' || kind !== previous, 'the same trick twice in a row');
    counts[kind]++;
    previous = kind;
  }
  return counts;
}

test('glides plus every trick: loops, zigzags, spins, zips and bursts', () => {
  const counts = kindCounts('normal');
  for (const kind of KINDS) assert.ok(counts[kind] > 300, `${kind}: ${JSON.stringify(counts)}`);
  assert.ok(counts.glide > counts.loop);
});

test('the zoomier the setting, the more tricks and the fewer plain glides', () => {
  assert.ok(kindCounts('chill').glide > kindCounts('normal').glide);
  assert.ok(kindCounts('normal').glide > kindCounts('zoomy').glide);
  assert.equal(
    pickKind(() => 0.5, 'bogus'),
    pickKind(() => 0.5, 'normal'),
  ); // unknown = normal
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

test('"normal" is as fast as zoomy used to be; zoomy is twice that', () => {
  assert.equal(SPEEDS.normal.pxPerSec, 900);
  assert.equal(SPEEDS.zoomy.pxPerSec, 1800);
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
  assert.ok(Math.abs(tiltDegrees(99999)) <= 28);
  assert.ok(tiltDegrees(900) > 20, 'a normal-speed flight leans well over');
});

test('no trail when still, a longer one when faster, never huge', () => {
  assert.equal(trailLength(0), 0);
  assert.equal(trailLength(100), 0);
  assert.ok(trailLength(600) > trailLength(200));
  assert.ok(trailLength(900) > 110, 'longer than the old 110 px cap');
  assert.ok(trailLength(99999) <= 240);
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

test('snappy easing: quick off the mark, a slight overshoot, then settles exactly', () => {
  const e = easeSnap(1);
  assert.equal(e(0), 0);
  assert.equal(e(1), 1);
  assert.ok(e(0.3) > 0.45, 'already almost half way after 30% of the time');
  const peak = Math.max(...Array.from({ length: 101 }, (_, i) => e(i / 100)));
  assert.ok(peak > 1.02 && peak < 1.06, `overshoot ${peak}`);
  assert.ok(e(0.99) < 1.005 && e(0.99) > 0.995, 'settled by the end');
  assert.ok(easeSnap(1.5)(0.8) > e(0.8) - 0.001, 'a harder snap overshoots more');
});

test('a zigzag swerves both ways and still starts and ends on its line', () => {
  const from = { x: 100, y: 400 };
  const to = { x: 1000, y: 400 };
  const path = buildZigzag(from, to);
  assert.ok(distance(path.at(0), from) < 1e-6 && distance(path.at(1), to) < 1e-6);
  const ys = Array.from({ length: 101 }, (_, i) => path.at(i / 100).y - 400);
  assert.ok(Math.max(...ys) > 70 && Math.min(...ys) < -70, 'swerves to both sides');
  assert.ok(path.length > 900);
  assert.equal(buildZigzag({ x: 0, y: 0 }, { x: 100, y: 0 }).length, 100); // too short: a glide
});

test('a zigzag or loop that would leave the screen is flown as a glide instead', () => {
  const tight = { ...range, maxY: range.minY + 10 };
  const plan = planFlight(
    'zigzag',
    { x: range.minX, y: range.minY },
    { x: range.maxX, y: range.minY },
    tight,
  );
  assert.equal(plan.kind, 'glide');
  const roomy = planFlight('zigzag', { x: range.minX, y: 400 }, { x: range.maxX, y: 400 }, range);
  assert.equal(roomy.kind, 'zigzag');
});

test('a burst is 2-3 quick hops that stay on screen and end where it says', () => {
  const rng = seeded(21);
  const seen = new Set();
  for (let i = 0; i < 200; i++) {
    const from = { x: 200 + rng() * 800, y: 150 + rng() * 500 };
    const { to, path } = buildBurst({ range, size, from, cursor: null, rng });
    seen.add(path.hops);
    assert.ok(path.hops === 2 || path.hops === 3);
    assert.ok(distance(path.at(0), from) < 1e-6 && distance(path.at(1), to) < 1e-6);
    assert.ok(path.length >= path.hops * 70);
    for (let s = 0; s <= 1; s += 0.01) {
      const p = clampPoint(range, path.at(s)); // the Roamer clamps arcs near the top edge
      assert.ok(distance(p, path.at(s)) <= 22 + 1e-6, 'only the hop arc may stray');
    }
  }
  assert.deepEqual([...seen].sort(), [2, 3]);
});

test('a burst keeps its hops clear of the cursor', () => {
  const cursor = { x: 600, y: 400 };
  const { to } = buildBurst({
    range,
    size,
    from: { x: 300, y: 400 },
    cursor,
    rng: seeded(5),
    hops: 3,
  });
  assert.ok(
    distanceToBox(cursor, to, size) >= AVOID_RADIUS || distance(to, { x: 300, y: 400 }) < 1,
  );
});

test('a zip goes all the way to the far edge of the screen', () => {
  const left = pickZipTarget({
    range,
    size,
    from: { x: range.minX + 50, y: 300 },
    cursor: null,
    rng: seeded(3),
  });
  assert.equal(left.x, range.maxX);
  const right = pickZipTarget({
    range,
    size,
    from: { x: range.maxX - 50, y: 300 },
    cursor: null,
    rng: seeded(3),
  });
  assert.equal(right.x, range.minX);
  assert.ok(left.y >= range.minY && left.y <= range.maxY);
});

test('a spin turns whole times and ends upright', () => {
  assert.equal(spinDegrees(1, 0), 0);
  assert.equal(spinDegrees(1, 1), 360);
  assert.equal(spinDegrees(2, 1), 720);
  assert.ok(spinDegrees(1, 0.5) === 180 && spinDegrees(1, 0.2) < spinDegrees(1, 0.4));
});

test('trick timings: zips and bursts are quick, spins are long enough to see', () => {
  assert.ok(
    flightDuration('zip', 1300, 'zoomy') >= 380 && flightDuration('zip', 1300, 'zoomy') <= 600,
  );
  assert.ok(flightDuration('zip', 1300, 'zoomy') < flightDuration('zip', 1300, 'chill'));
  assert.ok(flightDuration('spin', 200, 'zoomy') >= 800);
  assert.ok(flightDuration('burst', 400, 'zoomy', 3) >= 660);
  assert.ok(flightDuration('burst', 400, 'zoomy', 3) <= 3 * 520);
  assert.ok(flightDuration('glide', 1000, 'zoomy') < flightDuration('glide', 1000, 'normal'));
});
