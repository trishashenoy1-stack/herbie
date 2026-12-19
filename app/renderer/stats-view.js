// Pure display logic for the Stats tab: no DOM. Dates are the machine's local time,
// the same timezone the backend counts days in.

import { DEFAULT_SUBJECT, formatFocused } from './view.js';

const DAY_NAMES = ['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat'];
const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];

/** "2026-12-19" -> local Date at midnight (not UTC, which would shift the day). */
export function parseDay(iso) {
  const [y, m, d] = iso.split('-').map(Number);
  return new Date(y, m - 1, d);
}

/** Minutes, rounded down: the big numbers and bars use whole minutes. */
export const toMinutes = (seconds) => Math.floor(Math.max(0, seconds) / 60);

/** "1 h 5 m" style for tight spaces; "0 m" for nothing. */
export function shortDuration(seconds) {
  const m = toMinutes(seconds);
  if (m < 60) return `${m} m`;
  const h = Math.floor(m / 60);
  return m % 60 ? `${h} h ${m % 60} m` : `${h} h`;
}

/**
 * Bars for the 7-day chart. The scale always fits the goal line, so a quiet week
 * doesn't look like it hit the goal. Heights are % of the plot height.
 */
export function weekBars(week, goalMinutes, todayIso) {
  const minutes = week.map((w) => toMinutes(w.seconds));
  const top = Math.max(goalMinutes, ...minutes) * 1.15;
  const bars = week.map((w, i) => {
    const date = parseDay(w.date);
    const m = minutes[i];
    const isToday = w.date === todayIso;
    return {
      date: w.date,
      label: isToday ? 'Today' : DAY_NAMES[date.getDay()],
      minutes: m,
      height: top ? (m / top) * 100 : 0,
      isToday,
      metGoal: m >= goalMinutes,
      title: `${isToday ? 'Today' : `${DAY_NAMES[date.getDay()]} ${MONTHS[date.getMonth()]} ${date.getDate()}`}: ${shortDuration(w.seconds)}`,
    };
  });
  return { bars, goalHeight: top ? (goalMinutes / top) * 100 : 0 };
}

/** Top subjects with bar widths relative to the largest; the rest folded into "Other". */
export function subjectRows(subjects, max = 5) {
  if (!subjects.length) return [];
  const shown = subjects.slice(0, max);
  const rest = subjects.slice(max);
  if (rest.length) {
    shown.push({
      subject: `Other (${rest.length})`,
      seconds: rest.reduce((sum, s) => sum + s.seconds, 0),
      other: true,
    });
  }
  const biggest = Math.max(...shown.map((s) => s.seconds));
  return shown.map((s) => ({
    subject: s.subject,
    duration: shortDuration(s.seconds),
    width: biggest ? (s.seconds / biggest) * 100 : 0,
    other: Boolean(s.other),
  }));
}

export function streakText({ current, best }) {
  const days = (n) => `${n} day${n === 1 ? '' : 's'}`;
  return { current: days(current), best: days(best) };
}

export function goalProgress(todaySeconds, goalMinutes) {
  const minutes = toMinutes(todaySeconds);
  const met = minutes >= goalMinutes;
  return {
    minutes,
    percent: Math.min(100, (minutes / goalMinutes) * 100),
    text: met ? 'Daily goal done' : `${goalMinutes - minutes} min to your ${goalMinutes} min goal`,
    met,
  };
}

const two = (n) => String(n).padStart(2, '0');
const clock = (d) => `${d.getHours()}:${two(d.getMinutes())}`;

/** "Today 9:05", "Yesterday 14:00", "Thu Dec 18 9:05" (+ year if not this year). */
export function whenLabel(iso, now = new Date()) {
  const d = new Date(iso);
  const day = new Date(d.getFullYear(), d.getMonth(), d.getDate());
  const today = new Date(now.getFullYear(), now.getMonth(), now.getDate());
  const diff = Math.round((today - day) / 86_400_000);
  if (diff === 0) return `Today ${clock(d)}`;
  if (diff === 1) return `Yesterday ${clock(d)}`;
  const year = d.getFullYear() === now.getFullYear() ? '' : ` ${d.getFullYear()}`;
  return `${DAY_NAMES[d.getDay()]} ${MONTHS[d.getMonth()]} ${d.getDate()}${year} ${clock(d)}`;
}

/** An ISO timestamp as a <input type="datetime-local"> value, in local time. */
export function toLocalInput(iso) {
  const d = new Date(iso);
  return `${d.getFullYear()}-${two(d.getMonth() + 1)}-${two(d.getDate())}T${two(d.getHours())}:${two(d.getMinutes())}`;
}

/** A datetime-local value back to an ISO timestamp with timezone (UTC), or null. */
export function fromLocalInput(value) {
  if (!value) return null;
  const d = new Date(value); // datetime-local strings parse as local time
  return Number.isNaN(d.getTime()) ? null : d.toISOString();
}

/** The PATCH body for an edit form, sending only what changed. */
export function editBody(session, { subject, start, end }) {
  const body = {};
  const name = subject.trim() || DEFAULT_SUBJECT;
  if (name !== session.subject) body.subject = name;
  if (start !== toLocalInput(session.started_at)) body.started_at = fromLocalInput(start);
  if (end !== toLocalInput(session.ended_at)) body.ended_at = fromLocalInput(end);
  if (body.started_at === null || body.ended_at === null) return { error: 'Pick a start and end.' };
  return Object.keys(body).length ? { body } : { unchanged: true };
}

export function historyRow(session, now) {
  return {
    when: whenLabel(session.started_at, now),
    subject: session.subject,
    duration: formatFocused(session.focused_seconds),
  };
}

// Herbie's lines for milestones. One line, never guilt.
export const statLines = {
  goal({ streak, new_best: newBest }) {
    if (newBest) return `New record: a ${streak}-day streak!`;
    if (streak > 1) return `Daily goal done. That's ${streak} days in a row!`;
    return 'Daily goal done. Nice!';
  },
  confirmDelete: (session, now) =>
    `Delete the ${formatFocused(session.focused_seconds)} session from ${whenLabel(session.started_at, now)}? No undo.`,
};
