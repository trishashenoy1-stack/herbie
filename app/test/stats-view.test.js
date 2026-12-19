import assert from 'node:assert/strict';
import { test } from 'node:test';

import {
  editBody,
  fromLocalInput,
  goalProgress,
  parseDay,
  shortDuration,
  statLines,
  streakText,
  subjectRows,
  toLocalInput,
  weekBars,
  whenLabel,
} from '../renderer/stats-view.js';

// Local-time helpers so these tests pass in any timezone.
const local = (y, mo, d, h = 0, mi = 0) => new Date(y, mo - 1, d, h, mi);
const iso = (date) => date.toISOString();

test('parseDay keeps the local calendar day', () => {
  const d = parseDay('2026-12-19');
  assert.deepEqual([d.getFullYear(), d.getMonth(), d.getDate()], [2026, 11, 19]);
});

test('shortDuration', () => {
  assert.equal(shortDuration(59), '0 m');
  assert.equal(shortDuration(45 * 60), '45 m');
  assert.equal(shortDuration(90 * 60), '1 h 30 m');
  assert.equal(shortDuration(120 * 60), '2 h');
});

const week = (minutes) =>
  minutes.map((m, i) => ({ date: `2026-12-${String(13 + i).padStart(2, '0')}`, seconds: m * 60 }));

test('weekBars: the scale always fits the goal line', () => {
  const { bars, goalHeight } = weekBars(week([0, 0, 10, 0, 0, 0, 5]), 30, '2026-12-19');
  assert.ok(goalHeight < 100 && goalHeight > 80, 'goal near the top on a quiet week');
  assert.ok(bars[2].height < goalHeight);
  assert.equal(bars[6].label, 'Today');
  assert.equal(bars[6].isToday, true);
  assert.equal(bars[0].label, 'Sun'); // 2026-12-13
});

test('weekBars: a big day sets the scale; goal flags', () => {
  const { bars, goalHeight } = weekBars(week([120, 30, 29, 0, 0, 0, 0]), 30, '2026-12-19');
  assert.ok(bars[0].height > 85 && bars[0].height <= 100);
  assert.ok(Math.abs(bars[1].height - goalHeight) < 1e-9);
  assert.deepEqual(
    bars.slice(0, 3).map((b) => b.metGoal),
    [true, true, false],
  );
  assert.match(bars[0].title, /^Sun Dec 13: 2 h$/);
});

test('subjectRows: top 5 then Other, widths relative to the biggest', () => {
  const subjects = ['A', 'B', 'C', 'D', 'E', 'F', 'G'].map((s, i) => ({
    subject: s,
    seconds: (70 - i * 10) * 60,
  }));
  const rows = subjectRows(subjects);
  assert.equal(rows.length, 6);
  assert.equal(rows[0].width, 100);
  assert.deepEqual(rows[5], {
    subject: 'Other (2)',
    duration: '30 m',
    width: (30 / 70) * 100,
    other: true,
  });
  assert.deepEqual(subjectRows([]), []);
});

test('streak and goal text', () => {
  assert.deepEqual(streakText({ current: 1, best: 4 }), { current: '1 day', best: '4 days' });
  assert.deepEqual(goalProgress(10 * 60, 30), {
    minutes: 10,
    percent: (10 / 30) * 100,
    text: '20 min to your 30 min goal',
    met: false,
  });
  assert.equal(goalProgress(45 * 60, 30).percent, 100);
  assert.equal(goalProgress(45 * 60, 30).text, 'Daily goal done');
});

test('whenLabel: today, yesterday, older, other years', () => {
  const now = local(2026, 12, 19, 15);
  assert.equal(whenLabel(iso(local(2026, 12, 19, 9, 5)), now), 'Today 9:05');
  assert.equal(whenLabel(iso(local(2026, 12, 18, 23, 59)), now), 'Yesterday 23:59');
  assert.equal(whenLabel(iso(local(2026, 12, 16, 14, 0)), now), 'Wed Dec 16 14:00');
  assert.equal(whenLabel(iso(local(2025, 12, 31, 8, 30)), now), 'Wed Dec 31 2025 8:30');
});

test('datetime-local round trip is local time', () => {
  const start = local(2026, 12, 19, 9, 5);
  assert.equal(toLocalInput(iso(start)), '2026-12-19T09:05');
  assert.equal(fromLocalInput('2026-12-19T09:05'), iso(start));
  assert.equal(fromLocalInput(''), null);
});

test('editBody sends only what changed; blank subject becomes Focus', () => {
  const session = {
    subject: 'ODE',
    started_at: iso(local(2026, 12, 19, 9)),
    ended_at: iso(local(2026, 12, 19, 9, 30)),
  };
  const same = { subject: 'ODE', start: '2026-12-19T09:00', end: '2026-12-19T09:30' };
  assert.deepEqual(editBody(session, same), { unchanged: true });
  assert.deepEqual(editBody(session, { ...same, subject: '  ' }), { body: { subject: 'Focus' } });
  assert.deepEqual(editBody(session, { ...same, end: '2026-12-19T09:50' }), {
    body: { ended_at: iso(local(2026, 12, 19, 9, 50)) },
  });
  assert.match(editBody(session, { ...same, start: '' }).error, /start and end/);
});

test('goal lines: plain, streak, new record', () => {
  assert.equal(statLines.goal({ streak: 1, new_best: false }), 'Daily goal done. Nice!');
  assert.equal(
    statLines.goal({ streak: 4, new_best: false }),
    "Daily goal done. That's 4 days in a row!",
  );
  assert.equal(statLines.goal({ streak: 6, new_best: true }), 'New record: a 6-day streak!');
});

test('delete confirmation names time and size, not the subject', () => {
  const now = local(2026, 12, 19, 15);
  const line = statLines.confirmDelete(
    { subject: 'Secret', focused_seconds: 50 * 60, started_at: iso(local(2026, 12, 19, 9)) },
    now,
  );
  assert.equal(line, 'Delete the 50 min session from Today 9:00? No undo.');
});
