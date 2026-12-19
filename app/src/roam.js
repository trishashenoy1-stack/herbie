// Pure roaming logic: where he flies, how long it takes, what the path looks like. No
// Electron, no timers, no DOM, so all of it is unit-tested.
//
// Positions are the top-left of H.E.R.B.I.E.'s own box (not the big transparent window)
// in screen coordinates. `size` is { w, h } of that box.

export const MARGIN = 12; // keep this far inside the usable screen area
export const HEADROOM = 56; // transparent room above him in the compact window (hops, tilt)
export const AVOID_RADIUS = 80; // the cursor may not come closer than this while he roams
export const CURSOR_CALM_PX_PER_S = 250; // a cursor moving faster than this is *going* somewhere
export const MIN_TRAVEL = 180;

/** Pixels per second for the middle of a glide. Ease in/out makes the peak ~1.5x this. */
export const SPEEDS = Object.freeze({
  chill: { label: 'chill', pxPerSec: 260 },
  normal: { label: 'normal', pxPerSec: 480 },
  zoomy: { label: 'zoomy', pxPerSec: 900 },
});

export const DEFAULT_SETTINGS = Object.freeze({ enabled: true, speed: 'normal' });

/** Saved settings -> valid settings. With "Reduce motion" on and nothing saved, roaming is off. */
export function normalizeSettings(raw, { reduceMotion = false } = {}) {
  const saved = raw && typeof raw === 'object' ? raw : null;
  return {
    enabled: typeof saved?.enabled === 'boolean' ? saved.enabled : !reduceMotion,
    speed: Object.hasOwn(SPEEDS, saved?.speed) ? saved.speed : DEFAULT_SETTINGS.speed,
  };
}

// ---------------------------------------------------------------- geometry

/**
 * The part of the screen his box may occupy: inside the work area (so not under the menu
 * bar or dock), `margin` from every edge, and `headroom` below the top so the compact
 * window above him still fits.
 */
export function allowedRange(area, size, { margin = MARGIN, headroom = HEADROOM } = {}) {
  const minX = area.x + margin;
  const minY = area.y + Math.max(margin, headroom);
  return {
    minX,
    minY,
    maxX: Math.max(minX, area.x + area.width - size.w - margin),
    maxY: Math.max(minY, area.y + area.height - size.h - margin),
  };
}

export function clampPoint(range, p) {
  return {
    x: Math.min(range.maxX, Math.max(range.minX, p.x)),
    y: Math.min(range.maxY, Math.max(range.minY, p.y)),
  };
}

export const distance = (a, b) => Math.hypot(a.x - b.x, a.y - b.y);

/** Distance from a point to the box at `p` (0 when the point is inside it). */
export function distanceToBox(point, p, size) {
  const dx = Math.max(p.x - point.x, 0, point.x - (p.x + size.w));
  const dy = Math.max(p.y - point.y, 0, point.y - (p.y + size.h));
  return Math.hypot(dx, dy);
}

export const isOver = (cursor, p, size) => distanceToBox(cursor, p, size) === 0;

export const farFromCursor = (p, size, cursor, radius = AVOID_RADIUS) =>
  !cursor || distanceToBox(cursor, p, size) >= radius;

const between = (rng, lo, hi) => lo + rng() * (hi - lo);

// ---------------------------------------------------------------- choosing where to go

export function nextDelayMs(rng = Math.random) {
  return Math.round(between(rng, 20_000, 60_000));
}

/** Mostly a plain glide; sometimes a loop or a quick zip across the screen. */
export function pickKind(rng = Math.random) {
  const r = rng();
  if (r < 0.12) return 'loop';
  if (r < 0.22) return 'zip';
  return 'glide';
}

function farthestCorner(range, size, cursor) {
  const corners = [
    { x: range.minX, y: range.minY },
    { x: range.maxX, y: range.minY },
    { x: range.minX, y: range.maxY },
    { x: range.maxX, y: range.maxY },
  ];
  if (!cursor) return corners[0];
  return corners.reduce((best, c) =>
    distanceToBox(cursor, c, size) > distanceToBox(cursor, best, size) ? c : best,
  );
}

/**
 * A random spot to fly to: inside `range`, at least `minTravel` from where he is, and
 * clear of the cursor (with room to spare, so he doesn't land at its edge).
 */
export function pickTarget({
  range,
  size,
  from,
  cursor,
  rng = Math.random,
  minTravel = MIN_TRAVEL,
}) {
  const radius = AVOID_RADIUS + 40;
  for (let i = 0; i < 40; i++) {
    const p = { x: between(rng, range.minX, range.maxX), y: between(rng, range.minY, range.maxY) };
    if (distance(p, from) >= minTravel && farFromCursor(p, size, cursor, radius)) return p;
  }
  // A tiny or crowded screen: the corner farthest from the cursor is always valid.
  return farthestCorner(range, size, cursor);
}

/** A zip: across to the other side of the screen, a long way in one go. */
export function pickZipTarget({ range, size, from, cursor, rng = Math.random }) {
  const width = range.maxX - range.minX;
  const mid = range.minX + width / 2;
  const toRight = from.x < mid;
  for (let i = 0; i < 40; i++) {
    const x = toRight
      ? between(rng, range.minX + width * 0.7, range.maxX)
      : between(rng, range.minX, range.minX + width * 0.3);
    const p = { x, y: between(rng, range.minY, range.maxY) };
    if (farFromCursor(p, size, cursor, AVOID_RADIUS + 40)) return p;
  }
  return farthestCorner(range, size, cursor);
}

/** A short drift directly away from the cursor, kept inside the range. */
export function fleeTarget({ range, size, from, cursor, rng = Math.random }) {
  const center = { x: from.x + size.w / 2, y: from.y + size.h / 2 };
  let dx = center.x - cursor.x;
  let dy = center.y - cursor.y;
  const len = Math.hypot(dx, dy);
  if (len < 1) {
    const angle = rng() * Math.PI * 2;
    dx = Math.cos(angle);
    dy = Math.sin(angle);
  } else {
    dx /= len;
    dy /= len;
  }
  const step = between(rng, 170, 260);
  const away = clampPoint(range, { x: from.x + dx * step, y: from.y + dy * step });
  if (farFromCursor(away, size, cursor, AVOID_RADIUS + 20)) return away;
  // Pinned against an edge: go along it, or to the farthest corner.
  return farthestCorner(range, size, cursor);
}

// ---------------------------------------------------------------- paths and timing

export const easeInOutCubic = (t) => (t < 0.5 ? 4 * t * t * t : 1 - (-2 * t + 2) ** 3 / 2);
export const easeOutCubic = (t) => 1 - (1 - t) ** 3;

export const LOOP_RADIUS = 56;

/**
 * A path from `from` to `to` as a function of distance travelled: `at(s)`, s in 0..1 of the
 * total length. A loop does one full circle part-way along the straight line, curling to
 * one side (`side` 1 or -1).
 */
export function buildPath(kind, from, to, side = 1) {
  const lineLength = distance(from, to);
  const ux = lineLength ? (to.x - from.x) / lineLength : 1;
  const uy = lineLength ? (to.y - from.y) / lineLength : 0;
  if (kind !== 'loop' || lineLength < 4 * LOOP_RADIUS) {
    return {
      length: lineLength,
      at: (s) => ({ x: from.x + (to.x - from.x) * s, y: from.y + (to.y - from.y) * s }),
    };
  }
  // Tangent T = along the line; N = to the right-hand side (screen coordinates), so the
  // loop curls consistently. The circle touches the line at the entry point.
  const T = { x: ux, y: uy };
  const N = { x: -uy * side, y: ux * side };
  const R = LOOP_RADIUS;
  const pre = lineLength * 0.4;
  const circle = 2 * Math.PI * R;
  const total = lineLength + circle;
  return {
    length: total,
    at(s) {
      const d = Math.min(1, Math.max(0, s)) * total;
      const entry = { x: from.x + T.x * pre, y: from.y + T.y * pre };
      if (d <= pre) return { x: from.x + T.x * d, y: from.y + T.y * d };
      if (d <= pre + circle) {
        const th = (d - pre) / R;
        const a = Math.sin(th) * R;
        const b = (1 - Math.cos(th)) * R;
        return { x: entry.x + T.x * a + N.x * b, y: entry.y + T.y * a + N.y * b };
      }
      const rest = d - pre - circle;
      return { x: entry.x + T.x * rest, y: entry.y + T.y * rest };
    },
  };
}

/** Does the whole path stay inside the range? (Sampled; a loop bulges off its line.) */
export function pathInside(path, range, samples = 48) {
  for (let i = 0; i <= samples; i++) {
    const p = path.at(i / samples);
    if (p.x < range.minX - 0.5 || p.x > range.maxX + 0.5) return false;
    if (p.y < range.minY - 0.5 || p.y > range.maxY + 0.5) return false;
  }
  return true;
}

/** A loop that stays on screen: try both curl directions, else a plain glide. */
export function planFlight(kind, from, to, range) {
  if (kind !== 'loop' || !range) return { kind, path: buildPath(kind, from, to) };
  for (const side of [1, -1]) {
    const path = buildPath('loop', from, to, side);
    if (pathInside(path, range)) return { kind, path };
  }
  return { kind: 'glide', path: buildPath('glide', from, to) };
}

const clamp = (x, lo, hi) => Math.min(hi, Math.max(lo, x));

/** How long a flight takes, in ms. */
export function flightDuration(kind, pathLength, speed = 'normal') {
  const pps = (SPEEDS[speed] ?? SPEEDS.normal).pxPerSec;
  switch (kind) {
    case 'zip':
      return clamp((pathLength / (pps * 3)) * 1000, 300, 900);
    case 'loop':
      return clamp((pathLength / pps) * 1000, 1400, 5000);
    case 'flee': // a gentle drift: slow enough that a cursor can still catch him
      return clamp((pathLength / (pps * 0.6)) * 1000, 700, 2200);
    case 'home': // straight back, briskly, whatever the speed setting
    case 'float':
      return clamp(pathLength / 1.6, 350, 900);
    default:
      return clamp((pathLength / pps) * 1000, 600, 5000);
  }
}

export const easingFor = (kind) => (kind === 'zip' ? easeOutCubic : easeInOutCubic);

/** Lean into the direction of travel: -MAX..MAX degrees from horizontal velocity. */
export const MAX_TILT = 16;
export function tiltDegrees(vx, referenceSpeed = 700) {
  return clamp(vx / referenceSpeed, -1, 1) * MAX_TILT;
}

/** Length of the speed trail behind him, in px (none when he's nearly still). */
export function trailLength(speed) {
  return speed < 90 ? 0 : Math.min(110, Math.round(speed * 0.12));
}

// ---------------------------------------------------------------- compact window

/** Size of the compact window used while roaming, given his box and the full window. */
export function compactHeight(size, insetBottom, headroom = HEADROOM) {
  return Math.round(headroom + size.h + insetBottom);
}

// ---------------------------------------------------------------- his box <-> the window
// The window is bigger than he is and he is anchored to its bottom-right corner, so the
// distances from his box to that corner (`insets`: right, bottom, w, h) are the same for the
// full-size window and the compact one. That is what lets the window shrink and grow
// around him without him moving on screen.

export function originOf(bounds, insets) {
  return {
    x: bounds.x + bounds.width - insets.right - insets.w,
    y: bounds.y + bounds.height - insets.bottom - insets.h,
  };
}

export function boundsFor(origin, winSize, insets) {
  return {
    x: origin.x - (winSize.width - insets.right - insets.w),
    y: origin.y - (winSize.height - insets.bottom - insets.h),
    width: winSize.width,
    height: winSize.height,
  };
}
