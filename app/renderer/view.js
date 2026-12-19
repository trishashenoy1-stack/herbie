// Pure display logic: no DOM, no Electron. Shared by the renderer and the unit tests.

import { tiltDegrees, trailLength } from '../src/roam.js';

export function formatClock(totalSeconds) {
  const s = Math.max(0, Math.floor(totalSeconds));
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  const sec = String(s % 60).padStart(2, '0');
  return h > 0 ? `${h}:${String(m).padStart(2, '0')}:${sec}` : `${m}:${sec}`;
}

/** Focused time in words: "45 sec", "50 min", "1 h 20 min". */
export function formatFocused(totalSeconds) {
  const s = Math.max(0, Math.round(totalSeconds));
  if (s < 60) return `${s} sec`;
  const minutes = Math.floor(s / 60);
  if (minutes < 60) return `${minutes} min`;
  const h = Math.floor(minutes / 60);
  const m = minutes % 60;
  return m ? `${h} h ${m} min` : `${h} h`;
}

/** Paused, interrupted, or on a Pomodoro break: Herbie gets sleepy. */
export function isResting(session) {
  if (!session || session.ended_at) return false;
  if (session.status === 'paused' || session.status === 'interrupted') return true;
  return session.mode === 'pomodoro' && session.pomodoro?.phase === 'break';
}

/** Which skin image to show. Celebrating beats talking beats session state. */
export function artState({ session, talking = false, celebrating = false }) {
  if (celebrating) return 'celebrating';
  if (talking) return 'talking';
  if (session && !session.ended_at) return isResting(session) ? 'break' : 'focusing';
  return 'idle';
}

const clamp01 = (x) => Math.min(1, Math.max(0, x));

/**
 * What the progress ring shows for a session.
 * progress: 0..1 filled. label: the big number. caption: the small word under it.
 * tone: focus | break | paused (for colour).
 */
export function ringFor(session) {
  if (!session || session.ended_at) return null;
  const paused = session.status === 'paused' || session.status === 'interrupted';
  let ring;
  if (session.mode === 'countdown') {
    const target = session.target_minutes * 60;
    ring = {
      progress: clamp01(session.focused_seconds / target),
      label: formatClock(session.remaining_seconds),
      caption: 'left',
      tone: 'focus',
    };
  } else if (session.mode === 'pomodoro') {
    const p = session.pomodoro;
    const length = (p.phase === 'focus' ? p.focus_minutes : p.break_minutes) * 60;
    ring = {
      progress: clamp01(1 - p.phase_remaining_seconds / length),
      label: formatClock(p.phase_remaining_seconds),
      caption: p.phase === 'focus' ? `focus #${p.cycle}` : 'break',
      tone: p.phase === 'focus' ? 'focus' : 'break',
    };
  } else {
    ring = {
      progress: (session.focused_seconds % 3600) / 3600,
      label: formatClock(session.focused_seconds),
      caption: 'focused',
      tone: 'focus',
    };
  }
  return paused ? { ...ring, caption: 'paused', tone: 'paused' } : ring;
}

export function modeLabel(session) {
  if (session.mode === 'countdown') return `Countdown · ${session.target_minutes} min`;
  if (session.mode === 'pomodoro') {
    const p = session.pomodoro;
    return `Pomodoro ${p.focus_minutes}/${p.break_minutes} · cycle ${p.cycle}`;
  }
  return 'Stopwatch';
}

// ---------------------------------------------------------------- Herbie's lines
// Eager, upbeat lab-assistant robot. Short. Light humor. Never guilt-trippy.

// During a session Herbie never shows the subject; only the end summary names it.

/** What the backend saves when a session is started without a subject. */
export const DEFAULT_SUBJECT = 'Focus';

const pick = (options, rng = Math.random) => options[Math.floor(rng() * options.length)];

export const lines = {
  start: (rng) =>
    pick(
      ['Focus mode: on. Here we go!', "Timer's running. I'll keep quiet.", "Let's do this!"],
      rng,
    ),

  phase: (phase, cycle, rng) =>
    phase === 'break'
      ? pick(['Break time! Stretch those circuits.', 'Nice block! Go grab some water.'], rng)
      : pick([`Back to it. Round ${cycle}!`, `Round ${cycle}. Brain: engaged.`], rng),

  summary(session) {
    const time = formatFocused(session.focused_seconds);
    // "50 min on ODE problem set", or just "50 min focused" for an untitled session
    const what =
      session.subject && session.subject !== DEFAULT_SUBJECT
        ? `${time} on ${session.subject}`
        : `${time} focused`;
    if (session.status === 'completed') return `Session complete! ${what}.`;
    if (session.status === 'closed_after_crash') return `All tidied up. ${what}, saved.`;
    return `Nice work! ${what}.`;
  },

  recovery: (session) =>
    `Whoops, I got shut down mid-session. Keep going? ` +
    `(${formatFocused(session.focused_seconds)} so far.)`,

  resumed: () => 'Back online. Picking up where we left off!',

  offline: (problem) =>
    ({
      outdated: 'My brain is out of date. Restart the backend!',
      stream: "I can't hear the backend. Check its log?",
    })[problem] ?? "Can't reach my brain. Is the backend running?",
};

// ---------------------------------------------------------------- why Start is disabled

/**
 * Why the Start button can't be used right now, or null if it can. Never leave a
 * disabled button unexplained.
 */
export function startBlockedReason({ connected, problem, busy }) {
  if (!connected) {
    return (
      {
        unreachable: "Can't reach the backend. Is it running?",
        outdated: 'The backend is out of date. Restart it (npm run dev).',
        stream: "Can't open the live connection to the backend. Check its log.",
      }[problem] ?? 'Connecting to the backend…'
    );
  }
  return busy ? 'Working…' : null;
}

// ---------------------------------------------------------------- start form

export const FORM_LIMITS = Object.freeze({ min: 1, max: 1440 });

/**
 * Turn the start form's values into a /session/start body, or { error }.
 * The subject is optional: a blank one is sent as "" and the backend saves "Focus".
 */
export function startRequest({ subject, mode, minutes, focus, brk }) {
  const name = String(subject ?? '').trim();
  const num = (value, what) => {
    const n = Number(value);
    if (!Number.isInteger(n) || n < FORM_LIMITS.min || n > FORM_LIMITS.max) {
      throw new RangeError(`${what} must be a whole number from 1 to 1440.`);
    }
    return n;
  };
  try {
    if (mode === 'countdown')
      return { body: { subject: name, mode, minutes: num(minutes, 'Minutes') } };
    if (mode === 'pomodoro') {
      return {
        body: {
          subject: name,
          mode,
          focus_minutes: num(focus, 'Focus minutes'),
          break_minutes: num(brk, 'Break minutes'),
        },
      };
    }
    if (mode === 'stopwatch') return { body: { subject: name, mode } };
    return { error: 'Pick a mode.' };
  } catch (e) {
    return { error: e.message };
  }
}

// ---------------------------------------------------------------- roaming

/**
 * How wide the trail may be so it stays inside the window: it starts at his centre and runs
 * `angle` degrees (screen coordinates), and is cut where it would meet the window's edge.
 */
export function fitTrail(wanted, angle, center, viewport) {
  const rad = (angle * Math.PI) / 180;
  const dx = Math.cos(rad);
  const dy = Math.sin(rad);
  const room = (pos, size, d) =>
    Math.abs(d) < 1e-6 ? Infinity : (d > 0 ? size - pos : pos) / Math.abs(d);
  return Math.max(
    0,
    Math.min(wanted, room(center.x, viewport.w, dx), room(center.y, viewport.h, dy)),
  );
}

/**
 * May he wander right now? Only when nothing is going on: no session (he stays calm and at
 * home), no chat box or panel open, nothing he is saying, no model work in progress.
 */
export function roamAllowed({ session, panelOpen, chatOpen, bubble, thinking, celebrating }) {
  return !(session || panelOpen || chatOpen || bubble || thinking || celebrating);
}

/**
 * What the renderer draws for a roam message: lean into the flight (plus any trick spin),
 * trail behind him.
 */
export function roamVisuals(msg, { calm = false } = {}) {
  if (calm || !msg?.moving) return { tilt: 0, rot: 0, trail: 0, trailAngle: 0 };
  const speed = Math.hypot(msg.vx, msg.vy);
  return {
    tilt: tiltDegrees(msg.vx),
    rot: Number(msg.rot) || 0,
    trail: trailLength(speed),
    // The trail points the way he came from.
    trailAngle: (Math.atan2(msg.vy, msg.vx) * 180) / Math.PI + 180,
  };
}
