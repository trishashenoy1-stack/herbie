import assert from 'node:assert/strict';
import { test } from 'node:test';

import {
  artState,
  formatClock,
  formatFocused,
  isResting,
  lines,
  modeLabel,
  ringFor,
  startBlockedReason,
  startRequest,
} from '../renderer/view.js';

const base = {
  subject: 'ODE problem set',
  status: 'running',
  ended_at: null,
  focused_seconds: 0,
  remaining_seconds: null,
  target_minutes: null,
  pomodoro: null,
};
const countdown = (o = {}) => ({ ...base, mode: 'countdown', target_minutes: 50, ...o });
const stopwatch = (o = {}) => ({ ...base, mode: 'stopwatch', ...o });
const pomodoro = (p = {}, o = {}) => ({
  ...base,
  mode: 'pomodoro',
  pomodoro: {
    focus_minutes: 25,
    break_minutes: 5,
    phase: 'focus',
    cycle: 1,
    phase_remaining_seconds: 1500,
    ...p,
  },
  ...o,
});

test('formatClock', () => {
  assert.equal(formatClock(0), '0:00');
  assert.equal(formatClock(65.9), '1:05');
  assert.equal(formatClock(3000), '50:00');
  assert.equal(formatClock(3725), '1:02:05');
  assert.equal(formatClock(-3), '0:00');
});

test('formatFocused', () => {
  assert.equal(formatFocused(42), '42 sec');
  assert.equal(formatFocused(50 * 60), '50 min');
  assert.equal(formatFocused(80 * 60 + 20), '1 h 20 min');
  assert.equal(formatFocused(2 * 3600), '2 h');
});

test('ring: countdown shows time left and fills with focus', () => {
  const ring = ringFor(countdown({ focused_seconds: 1500, remaining_seconds: 1500 }));
  assert.deepEqual(ring, { progress: 0.5, label: '25:00', caption: 'left', tone: 'focus' });
});

test('ring: pomodoro follows the current phase', () => {
  const focus = ringFor(pomodoro({ phase_remaining_seconds: 300, cycle: 2 }));
  assert.equal(focus.caption, 'focus #2');
  assert.equal(focus.progress, 0.8);
  assert.equal(focus.label, '5:00');
  const brk = ringFor(pomodoro({ phase: 'break', phase_remaining_seconds: 60 }));
  assert.equal(brk.tone, 'break');
  assert.equal(brk.caption, 'break');
  assert.equal(brk.progress, 0.8);
});

test('ring: stopwatch shows focused time, filling once an hour', () => {
  const ring = ringFor(stopwatch({ focused_seconds: 3600 + 900 }));
  assert.equal(ring.label, '1:15:00');
  assert.equal(ring.progress, 0.25);
});

test('ring: paused and interrupted sessions say paused', () => {
  for (const status of ['paused', 'interrupted']) {
    const ring = ringFor(countdown({ status, focused_seconds: 60, remaining_seconds: 2940 }));
    assert.equal(ring.caption, 'paused');
    assert.equal(ring.tone, 'paused');
  }
});

test('ring: none without an open session', () => {
  assert.equal(ringFor(null), null);
  assert.equal(ringFor(stopwatch({ ended_at: '2026-12-19T10:00:00+00:00' })), null);
});

test('progress is clamped', () => {
  assert.equal(ringFor(countdown({ focused_seconds: 9999, remaining_seconds: 0 })).progress, 1);
});

test('resting = paused, interrupted or pomodoro break', () => {
  assert.equal(isResting(stopwatch()), false);
  assert.equal(isResting(stopwatch({ status: 'paused' })), true);
  assert.equal(isResting(stopwatch({ status: 'interrupted' })), true);
  assert.equal(isResting(pomodoro({ phase: 'break' })), true);
  assert.equal(isResting(null), false);
});

test('art state precedence', () => {
  assert.equal(artState({ session: null }), 'idle');
  assert.equal(artState({ session: stopwatch() }), 'focusing');
  assert.equal(artState({ session: pomodoro({ phase: 'break' }) }), 'break');
  assert.equal(artState({ session: stopwatch({ status: 'paused' }) }), 'break');
  assert.equal(artState({ session: stopwatch(), talking: true }), 'talking');
  assert.equal(artState({ session: stopwatch(), talking: true, celebrating: true }), 'celebrating');
});

test('mode labels', () => {
  assert.equal(modeLabel(countdown()), 'Countdown · 50 min');
  assert.equal(modeLabel(pomodoro({ cycle: 3 })), 'Pomodoro 25/5 · cycle 3');
  assert.equal(modeLabel(stopwatch()), 'Stopwatch');
});

test('summary lines name minutes and subject, never guilt', () => {
  const s = { subject: 'ODE problem set', focused_seconds: 50 * 60 };
  assert.equal(
    lines.summary({ ...s, status: 'completed' }),
    'Session complete! 50 min on ODE problem set.',
  );
  assert.equal(
    lines.summary({ ...s, status: 'ended', focused_seconds: 7 * 60 }),
    'Nice work! 7 min on ODE problem set.',
  );
  assert.match(
    lines.summary({ ...s, status: 'closed_after_crash' }),
    /50 min on ODE problem set, saved/,
  );
});

test('summary for an untitled session says "focused", not "on Focus"', () => {
  const s = { subject: 'Focus', status: 'completed', focused_seconds: 25 * 60 };
  assert.equal(lines.summary(s), 'Session complete! 25 min focused.');
  assert.equal(lines.summary({ ...s, status: 'ended' }), 'Nice work! 25 min focused.');
});

test('lines shown during a session never mention the subject', () => {
  const session = { subject: 'ODE problem set', focused_seconds: 600 };
  const during = [0, 0.5, 0.99].flatMap((r) => [
    lines.start(() => r),
    lines.phase('break', 1, () => r),
    lines.phase('focus', 2, () => r),
  ]);
  during.push(lines.recovery(session), lines.resumed());
  for (const line of during) assert.ok(!line.includes('ODE'), `mentions subject: ${line}`);
});

test('every line stays short', () => {
  const rngs = [() => 0, () => 0.99];
  const all = rngs.flatMap((rng) => [
    lines.start(rng),
    lines.phase('break', 1, rng),
    lines.phase('focus', 2, rng),
  ]);
  all.push(
    lines.offline(),
    lines.resumed(),
    lines.recovery({ subject: 'ODE', focused_seconds: 600 }),
  );
  for (const line of all) assert.ok(line.length <= 90, `too long: ${line}`);
  assert.equal(
    lines.phase('focus', 3, () => 0),
    'Back to it. Round 3!',
  );
});

test('startRequest builds bodies per mode', () => {
  assert.deepEqual(startRequest({ subject: '  ODE ', mode: 'countdown', minutes: '50' }), {
    body: { subject: 'ODE', mode: 'countdown', minutes: 50 },
  });
  assert.deepEqual(startRequest({ subject: 'R', mode: 'pomodoro', focus: '50', brk: '10' }), {
    body: { subject: 'R', mode: 'pomodoro', focus_minutes: 50, break_minutes: 10 },
  });
  assert.deepEqual(startRequest({ subject: 'R', mode: 'stopwatch', minutes: '' }), {
    body: { subject: 'R', mode: 'stopwatch' },
  });
});

test('startRequest: the subject is optional', () => {
  for (const subject of ['', '   ', undefined]) {
    assert.deepEqual(startRequest({ subject, mode: 'countdown', minutes: '50' }), {
      body: { subject: '', mode: 'countdown', minutes: 50 },
    });
  }
});

test('startRequest rejects bad input with a friendly message', () => {
  assert.match(startRequest({ subject: 'R', mode: 'countdown', minutes: '0' }).error, /1 to 1440/);
  assert.match(
    startRequest({ subject: 'R', mode: 'countdown', minutes: '2.5' }).error,
    /whole number/,
  );
  assert.match(
    startRequest({ subject: 'R', mode: 'pomodoro', focus: '25', brk: '' }).error,
    /Break/,
  );
});

test('a disabled Start always says why', () => {
  const ok = { connected: true, problem: null, busy: false };
  assert.equal(startBlockedReason(ok), null);
  assert.equal(startBlockedReason({ ...ok, busy: true }), 'Working…');
  const down = { connected: false, busy: false };
  assert.match(startBlockedReason({ ...down, problem: 'unreachable' }), /Can't reach the backend/);
  assert.match(startBlockedReason({ ...down, problem: 'outdated' }), /out of date.*Restart/);
  assert.match(startBlockedReason({ ...down, problem: 'stream' }), /live connection/);
  assert.equal(startBlockedReason({ ...down, problem: null }), 'Connecting to the backend…');
});

test('Herbie says what is wrong with the backend, briefly', () => {
  assert.match(lines.offline('outdated'), /out of date/);
  assert.match(lines.offline('stream'), /can't hear/i);
  assert.match(lines.offline('unreachable'), /Can't reach/);
  assert.match(lines.offline(undefined), /Can't reach/);
  for (const p of ['outdated', 'stream', 'unreachable']) assert.ok(lines.offline(p).length <= 90);
});

import { fitTrail, roamAllowed, roamVisuals } from '../renderer/view.js';

const quiet = {
  session: null,
  panelOpen: false,
  chatOpen: false,
  bubble: null,
  thinking: false,
  celebrating: false,
};

test('he may roam only when nothing at all is going on', () => {
  assert.equal(roamAllowed(quiet), true);
});

test('he never roams during a focus session, whatever else is true', () => {
  for (const status of ['running', 'paused', 'interrupted']) {
    assert.equal(roamAllowed({ ...quiet, session: { status } }), false);
  }
});

test('an open chat box, an open panel, a bubble, the model working or a celebration all stop roaming', () => {
  for (const busy of [
    { chatOpen: true },
    { panelOpen: true },
    { bubble: { text: 'hi' } },
    { thinking: true },
    { celebrating: true },
  ]) {
    assert.equal(roamAllowed({ ...quiet, ...busy }), false, JSON.stringify(busy));
  }
});

test('flight visuals: lean into the direction, trail behind, nothing when still', () => {
  const right = roamVisuals({ moving: true, vx: 600, vy: 0 });
  assert.ok(right.tilt > 0 && right.trail > 0);
  assert.ok(Math.abs(right.trailAngle - 180) < 1e-9); // trailing off to the left
  const left = roamVisuals({ moving: true, vx: -600, vy: 0 });
  assert.ok(left.tilt < 0);
  const up = roamVisuals({ moving: true, vx: 0, vy: -600 });
  assert.ok(Math.abs(up.trailAngle - 90) < 1e-9); // trailing downward (screen y grows down)
  assert.deepEqual(roamVisuals({ moving: false, vx: 0, vy: 0 }), {
    tilt: 0,
    rot: 0,
    trail: 0,
    trailAngle: 0,
  });
});

test('with Reduce motion on there is no tilt and no trail', () => {
  assert.deepEqual(roamVisuals({ moving: true, vx: 900, vy: 100 }, { calm: true }), {
    tilt: 0,
    rot: 0,
    trail: 0,
    trailAngle: 0,
  });
});

test('a spin trick adds its rotation to the lean', () => {
  assert.equal(roamVisuals({ moving: true, vx: 300, vy: 0, rot: 200 }).rot, 200);
  assert.equal(roamVisuals({ moving: true, vx: 300, vy: 0 }).rot, 0);
  assert.equal(roamVisuals({ moving: true, vx: 300, vy: 0, rot: 200 }, { calm: true }).rot, 0);
});

test('the trail is cut where the window ends', () => {
  const center = { x: 300, y: 200 };
  const viewport = { w: 620, h: 222 };
  assert.equal(fitTrail(150, 180, center, viewport), 150); // room to the left
  assert.equal(fitTrail(900, 180, center, viewport), 300); // runs out at the left edge
  assert.equal(fitTrail(900, 0, center, viewport), 320); // and at the right edge
  assert.ok(Math.abs(fitTrail(900, 90, center, viewport) - 22) < 1e-6); // straight down: 22 px
  assert.ok(Math.abs(fitTrail(900, 270, center, viewport) - 200) < 1e-6); // straight up
  assert.ok(fitTrail(900, 45, center, viewport) <= 22 * Math.SQRT2 + 1e-6);
});
