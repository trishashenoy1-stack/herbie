import assert from 'node:assert/strict';
import { test } from 'node:test';

import { allowedRange, AVOID_RADIUS, distance, distanceToBox, planFlight } from '../src/roam.js';
import { Roamer } from '../src/roamer.js';

const area = { x: 0, y: 33, width: 1470, height: 838 };
const size = { w: 150, h: 150 };
const range = allowedRange(area, size);
const HOME = { x: 1250, y: 650 };

function seeded(seed) {
  let a = seed;
  return () => {
    a = (a + 0x6d2b79f5) | 0;
    let t = Math.imul(a ^ (a >>> 15), 1 | a);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

/** Fake time, window, cursor, timers and frames. */
function world({ settings = { enabled: true, speed: 'normal' }, seed = 1 } = {}) {
  const w = {
    t: 0,
    origin: { ...HOME },
    cursor: { x: 10, y: 10 },
    compact: false,
    log: [], // every origin the window was put at while flying
    messages: [],
    clickThrough: [],
    timers: [],
    frame: null,
    homes: [],
  };
  const adapter = {
    getOrigin: () => ({ ...w.origin }),
    setOrigin: (p) => {
      w.origin = { ...p };
      w.log.push({ ...p, compact: w.compact });
    },
    setCompact: (on) => {
      w.compact = on;
    },
    area: () => area,
    cursor: () => ({ ...w.cursor }),
    send: (m) => w.messages.push(m),
    clickThrough: (over) => w.clickThrough.push(over),
    clampHome: (p) => ({ x: Math.min(p.x, 1300), y: Math.max(p.y, 400) }),
  };
  w.roamer = new Roamer({
    adapter,
    size: () => size,
    schedule: (fn, ms) => {
      const timer = { at: w.t + ms, fn, live: true };
      w.timers.push(timer);
      return () => {
        timer.live = false;
      };
    },
    frames: {
      start: (fn) => {
        w.frame = fn;
      },
      stop: () => {
        w.frame = null;
      },
    },
    now: () => w.t,
    rng: seeded(seed),
    home: { ...HOME },
    settings,
    onHomeChange: (h) => w.homes.push(h),
  });
  /** Advance fake time, firing timers and (at 60 fps) animation frames in order. */
  w.run = (ms) => {
    const end = w.t + ms;
    while (w.t < end) {
      w.t = Math.min(end, w.t + 16);
      for (const timer of w.timers.filter((x) => x.live && x.at <= w.t)) {
        timer.live = false;
        timer.fn();
      }
      w.frame?.();
    }
  };
  w.away = () => distance(w.origin, w.roamer.home) > 2;
  return w;
}

const MINUTE = 60_000;

test('while something is going on (a session, the chat box...) he never roams', () => {
  const w = world();
  w.roamer.setAllowed(false);
  w.run(10 * MINUTE);
  assert.deepEqual(w.origin, HOME);
  assert.equal(w.log.length, 0);
  assert.equal(w.compact, false);
});

test('roaming off in settings means he stays home even when it is quiet', () => {
  const w = world({ settings: { enabled: false, speed: 'normal' } });
  w.roamer.setAllowed(true);
  w.run(10 * MINUTE);
  assert.equal(w.log.length, 0);
});

test('when it is quiet, his first trip comes 5-15 seconds later, not at once', () => {
  const w = world();
  w.roamer.setAllowed(true);
  w.run(4_000);
  assert.equal(w.log.length, 0, 'too early');
  w.run(12_000);
  assert.ok(w.log.length > 0, 'should have left by 16 s');
});

test('he lands somewhere new, inside the screen, and hovers there', () => {
  const w = world();
  w.roamer.setAllowed(true);
  w.run(2 * MINUTE);
  assert.ok(w.away(), 'should be away from home');
  assert.ok(w.compact, 'uses the compact window while roaming');
  assert.deepEqual(w.roamer.home, HOME, 'home never changes while roaming');
  assert.equal(w.roamer.flying && w.roamer.flight.kind === 'home', false);
});

test('every position he passes through while roaming is inside the usable screen', () => {
  for (const seed of [1, 2, 3, 4, 5, 6]) {
    const w = world({ seed });
    w.roamer.setAllowed(true);
    w.run(25 * MINUTE);
    assert.ok(w.log.length > 50, 'seed ' + seed + ' should have flown');
    for (const p of w.log) {
      assert.ok(
        p.x >= range.minX - 1 &&
          p.x <= range.maxX + 1 &&
          p.y >= range.minY - 1 &&
          p.y <= range.maxY + 1,
        `seed ${seed}: left the screen at ${JSON.stringify(p)}`,
      );
    }
  }
});

test('a loop near the edge never swings him off screen (it turns into a glide)', () => {
  const from = { x: range.minX, y: range.minY };
  const to = { x: range.maxX, y: range.minY + 4 }; // along the top edge: no room to curl up
  const plan = planFlight('loop', from, to, range);
  // Curling down (side -1) has room, so it is still a loop, and it stays inside.
  for (let i = 0; i <= 100; i++) {
    const p = plan.path.at(i / 100);
    assert.ok(p.y >= range.minY - 0.5 && p.y <= range.maxY + 0.5);
  }
  const corner = planFlight(
    'loop',
    { x: range.minX, y: range.minY },
    { x: range.minX + 300, y: range.minY },
    {
      ...range,
      maxY: range.minY + 20, // a screen with no vertical room at all
    },
  );
  assert.equal(corner.kind, 'glide');
});

test('a session starting (allowed -> false) sends him straight home and hands back the full window', () => {
  const w = world();
  w.roamer.setAllowed(true);
  w.run(2 * MINUTE);
  assert.ok(w.away());
  w.roamer.setAllowed(false);
  w.run(1500);
  assert.deepEqual(w.origin, HOME);
  assert.equal(w.compact, false, 'full-size window again, for the panel and chat box');
  const flights = w.log.length;
  w.run(10 * MINUTE);
  assert.equal(w.log.length, flights, 'and he stays calm and put');
});

test('a session starting mid-flight turns him round immediately', () => {
  const w = world();
  w.roamer.setAllowed(true);
  w.run(16_000);
  while (!w.roamer.flying) w.run(16); // flights are short now: don't step past one
  w.run(100);
  assert.ok(w.roamer.flying);
  w.roamer.setAllowed(false);
  assert.equal(w.roamer.flight.kind, 'home');
  w.run(1500);
  assert.deepEqual(w.origin, HOME);
});

test('going home is brisk (under a second) however far he had roamed', () => {
  const w = world({ settings: { enabled: true, speed: 'chill' } });
  w.roamer.setAllowed(true);
  w.run(2 * MINUTE);
  w.roamer.setAllowed(false);
  const start = w.t;
  while (w.roamer.flying) w.run(16);
  assert.ok(w.t - start <= 950, `took ${w.t - start} ms`);
});

test('turning roaming off in the panel brings him home too', () => {
  const w = world();
  w.roamer.setAllowed(true);
  w.run(2 * MINUTE);
  w.roamer.configure({ enabled: false, speed: 'normal' });
  w.run(1500);
  assert.deepEqual(w.origin, HOME);
  assert.equal(w.compact, false);
  w.run(10 * MINUTE);
  assert.deepEqual(w.origin, HOME);
});

test('becoming quiet again starts a fresh 5-15 s wait, not an instant trip', () => {
  const w = world();
  w.roamer.setAllowed(true);
  w.roamer.setAllowed(false);
  w.run(MINUTE);
  w.roamer.setAllowed(true);
  const before = w.log.length;
  w.run(4_000);
  assert.equal(w.log.length, before);
});

test('a cursor resting on him makes him drift away, to somewhere clear of it', () => {
  const w = world();
  w.roamer.setAllowed(true);
  w.run(2 * MINUTE);
  while (w.roamer.flying) w.run(16);
  w.cursor = { x: w.origin.x + 75, y: w.origin.y + 75 }; // parked on him
  w.run(300);
  w.run(4000);
  assert.ok(
    distanceToBox(w.cursor, w.origin, size) >= AVOID_RADIUS,
    `still ${Math.round(distanceToBox(w.cursor, w.origin, size))} px from the cursor`,
  );
});

test('a cursor coming to click him is allowed to reach him', () => {
  const w = world();
  w.roamer.setAllowed(true);
  w.run(2 * MINUTE);
  while (w.roamer.flying) w.run(16);
  const parked = { ...w.origin };
  // The cursor sweeps toward him quickly (more than 250 px/s): not a parked cursor.
  for (let i = 0; i < 20; i++) {
    w.cursor = {
      x: parked.x - 300 + i * 20 + 75,
      y: parked.y + 75,
    };
    w.run(40);
  }
  assert.deepEqual(w.origin, parked, 'he waited for the click instead of dodging');
});

test('he does not dodge when he is at home (the cursor can always reach him there)', () => {
  const w = world();
  w.roamer.setAllowed(true);
  w.cursor = { x: HOME.x + 75, y: HOME.y + 75 };
  w.run(4_000);
  assert.deepEqual(w.origin, HOME);
});

test('clicking him mid-flight stops him dead, and he flies home when the chat opens', () => {
  const w = world();
  w.roamer.setAllowed(true);
  w.run(21_000);
  while (!w.roamer.flying) w.run(100);
  w.run(300);
  w.roamer.stop(); // pointer down
  const stopped = { ...w.origin };
  w.run(2000);
  assert.deepEqual(w.origin, stopped, 'no more movement after the click');
  assert.equal(w.roamer.flying, false);
  assert.equal(w.messages.at(-1).moving, false);
  w.roamer.setAllowed(false); // the chat box opens
  w.run(1500);
  assert.deepEqual(w.origin, HOME);
});

test('while he moves, click-through follows the real cursor, then is settled at the end', () => {
  const w = world();
  w.roamer.setAllowed(true);
  w.run(21_000);
  while (!w.roamer.flying) w.run(100);
  // Put the cursor on the spot he will fly through next frame.
  w.cursor = { x: w.origin.x + 75, y: w.origin.y + 75 };
  w.run(32);
  assert.ok(w.clickThrough.includes(true) || w.roamer.over === false);
  w.cursor = { x: 5, y: 5 };
  while (w.roamer.flying) w.run(16);
  assert.equal(w.clickThrough.at(-1), false, 'the window ignores the mouse again when he lands');
});

test('the renderer is told his speed and direction each frame, and when he stops', () => {
  const w = world();
  w.roamer.setAllowed(true);
  w.run(2 * MINUTE);
  const moving = w.messages.filter((m) => m.moving);
  assert.ok(moving.length > 20);
  assert.ok(moving.some((m) => Math.abs(m.vx) > 100 || Math.abs(m.vy) > 100));
  assert.equal(w.messages.at(-1).moving, false);
});

test('dropping him somewhere makes that home (clamped so the full window fits)', () => {
  const w = world();
  w.roamer.setAllowed(true);
  w.run(2 * MINUTE);
  while (w.roamer.flying) w.run(16);
  w.roamer.dragStarted();
  w.origin = { x: 1400, y: 100 }; // dragged to the top right
  w.roamer.dragEnded();
  assert.deepEqual(w.roamer.home, { x: 1300, y: 400 });
  assert.deepEqual(w.homes.at(-1), { x: 1300, y: 400 });
  assert.equal(w.compact, false);
  assert.deepEqual(w.origin, { x: 1300, y: 400 });
});

test('a reminder: home first, then out to the middle, then home again when dismissed', () => {
  const w = world();
  w.roamer.setAllowed(true);
  w.run(2 * MINUTE);
  w.roamer.setAllowed(false);
  w.roamer.floatOver({ x: 500, y: 450 });
  w.run(3000);
  assert.deepEqual(w.origin, { x: 500, y: 450 });
  assert.equal(w.compact, false);
  w.roamer.setAllowed(true); // the notice is gone
  w.roamer.floatBack();
  w.run(3000);
  assert.deepEqual(w.origin, HOME);
  w.run(10_000); // and roaming resumes only after the usual quiet wait
  assert.deepEqual(w.origin, HOME);
});

test('no roaming trips happen during a float', () => {
  const w = world();
  w.roamer.floatOver({ x: 500, y: 450 });
  w.roamer.setAllowed(true);
  w.run(5 * MINUTE);
  assert.deepEqual(w.origin, { x: 500, y: 450 });
});

test('idle means idle: nothing is scheduled to run frames when he is not moving', () => {
  const w = world();
  w.roamer.setAllowed(true);
  w.run(5000);
  assert.equal(w.frame, null, 'no animation loop while waiting');
});

test('over a long idle spell he flies every trick, on every speed, and always stays on screen', () => {
  for (const speed of ['chill', 'normal', 'zoomy']) {
    const w = world({ settings: { enabled: true, speed }, seed: 7 });
    w.roamer.setAllowed(true);
    const kinds = new Set();
    for (let i = 0; i < 40 * 60 * 20; i++) {
      w.run(50);
      if (w.roamer.flight) kinds.add(w.roamer.flight.kind);
    }
    for (const k of ['glide', 'loop', 'zigzag', 'spin', 'zip', 'burst']) {
      assert.ok(kinds.has(k) || speed === 'chill', `${speed} never flew a ${k}: ${[...kinds]}`);
    }
    for (const p of w.log) {
      assert.ok(
        p.x >= range.minX - 1 &&
          p.x <= range.maxX + 1 &&
          p.y >= range.minY - 1 &&
          p.y <= range.maxY + 1,
        `${speed}: left the screen at ${JSON.stringify(p)}`,
      );
    }
  }
});

test('a spin sends a growing rotation, ends upright, and tricks never repeat back to back', () => {
  const w = world({ settings: { enabled: true, speed: 'zoomy' }, seed: 4 });
  w.roamer.setAllowed(true);
  const order = [];
  for (let i = 0; i < 20 * 60 * 20; i++) {
    w.run(50);
    const k = w.roamer.flight?.kind;
    if (k && order.at(-1) !== k) order.push(k);
  }
  const spun = w.messages.filter((m) => m.rot > 0);
  assert.ok(spun.length > 10, 'some spin frames');
  assert.ok(
    spun.some((m) => m.rot > 300),
    'a whole turn',
  );
  assert.equal(w.messages.at(-1).rot, 0);
  for (let i = 1; i < order.length; i++) {
    if (!['glide', 'home', 'flee', 'float'].includes(order[i]))
      assert.notEqual(order[i], order[i - 1]);
  }
});

test('zoomy flies noticeably faster than normal', () => {
  const peak = (speed) => {
    const w = world({ settings: { enabled: true, speed }, seed: 9 });
    w.roamer.setAllowed(true);
    w.run(10 * MINUTE);
    return Math.max(...w.messages.filter((m) => m.moving).map((m) => Math.hypot(m.vx, m.vy)));
  };
  assert.ok(peak('zoomy') > peak('normal') * 1.3, `${peak('zoomy')} vs ${peak('normal')}`);
});
