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

/** Average pixels per second of a glide (the snappy easing peaks at roughly twice this). */
export const SPEEDS = Object.freeze({
  chill: { label: 'chill', pxPerSec: 450 },
  normal: { label: 'normal', pxPerSec: 900 },
  zoomy: { label: 'zoomy', pxPerSec: 1800 },
});

/** The compact roaming window is this much wider, to the left, so a long trail has room. */
export const TRAIL_ROOM = 240;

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
  return Math.round(between(rng, 5_000, 15_000));
}

export const KINDS = Object.freeze(['glide', 'loop', 'zigzag', 'spin', 'zip', 'burst']);

/** How often each flight comes up. The zoomier the setting, the more tricks. */
const WEIGHTS = Object.freeze({
  chill: { glide: 0.55, loop: 0.1, zigzag: 0.1, spin: 0.05, zip: 0.08, burst: 0.12 },
  normal: { glide: 0.3, loop: 0.12, zigzag: 0.14, spin: 0.12, zip: 0.14, burst: 0.18 },
  zoomy: { glide: 0.12, loop: 0.14, zigzag: 0.16, spin: 0.16, zip: 0.2, burst: 0.22 },
});

/** A glide or a trick. The same trick never comes twice in a row. */
export function pickKind(rng = Math.random, speed = 'normal', previous = null) {
  const weights = WEIGHTS[speed] ?? WEIGHTS.normal;
  let r = rng();
  let picked = 'glide';
  for (const kind of KINDS) {
    if (r < weights[kind]) {
      picked = kind;
      break;
    }
    r -= weights[kind];
  }
  return picked !== 'glide' && picked === previous ? 'glide' : picked;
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

/** A zip: all the way to the far edge of the screen, in one go. */
export function pickZipTarget({ range, size, from, cursor, rng = Math.random }) {
  const toRight = from.x < range.minX + (range.maxX - range.minX) / 2;
  const x = toRight ? range.maxX : range.minX;
  for (let i = 0; i < 40; i++) {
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

/**
 * Snappy: gets up to speed fast, swings a little past the target (`overshoot` ~ 1 is about
 * 4% of the distance) and settles back onto it. The path functions below keep going past
 * their end for the overshoot; the Roamer keeps the result on screen.
 */
export function easeSnap(overshoot = 1) {
  const c3 = overshoot + 1;
  return (t) => {
    const x = Math.min(1, Math.max(0, t)) ** 1.5 - 1;
    return 1 + c3 * x ** 3 + overshoot * x ** 2;
  };
}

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
      const d = Math.max(0, s) * total; // past the end it carries on straight (easing overshoot)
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

/** Triangle wave: 0 at whole and half numbers, +1 / -1 in between. */
const triangle = (x) => (2 / Math.PI) * Math.asin(Math.sin(2 * Math.PI * x));

/** Sampled length of a path whose `at(s)` is defined for s in 0..1. */
function measure(at, samples = 64) {
  let length = 0;
  let last = at(0);
  for (let i = 1; i <= samples; i++) {
    const p = at(i / samples);
    length += distance(last, p);
    last = p;
  }
  return length;
}

export const ZIGZAG_AMPLITUDE = 80;
export const ZIGZAG_TURNS = 3; // swerves: left, right, left

/** Sharp left-right swerves along the line from `from` to `to` (`side` flips which way first). */
export function buildZigzag(from, to, side = 1) {
  const lineLength = distance(from, to);
  if (lineLength < 260) return buildPath('glide', from, to);
  const nx = (-(to.y - from.y) / lineLength) * side;
  const ny = ((to.x - from.x) / lineLength) * side;
  const at = (s) => {
    const sc = Math.min(1, Math.max(0, s));
    const off = ZIGZAG_AMPLITUDE * triangle(ZIGZAG_TURNS * sc * 0.5);
    return {
      x: from.x + (to.x - from.x) * s + nx * off,
      y: from.y + (to.y - from.y) * s + ny * off,
    };
  };
  return { length: measure(at), at };
}

const HOP_HEIGHT = 22;

/**
 * An excited burst: 2-3 quick hops in different directions, ending wherever the last one
 * lands. Returns { to, path } with `path.hops`; each hop eases in and out and arcs upward.
 */
export function buildBurst({ range, size, from, cursor, rng = Math.random, hops }) {
  const count = hops ?? (rng() < 0.5 ? 2 : 3);
  const points = [from];
  for (let i = 0; i < count; i++) {
    const here = points[i];
    let next = here;
    for (let tries = 0; tries < 12; tries++) {
      const angle = rng() * Math.PI * 2;
      const hop = between(rng, 110, 190);
      const candidate = clampPoint(range, {
        x: here.x + Math.cos(angle) * hop,
        y: here.y + Math.sin(angle) * hop,
      });
      if (
        distance(candidate, here) >= 70 &&
        farFromCursor(candidate, size, cursor, AVOID_RADIUS + 40)
      ) {
        next = candidate;
        break;
      }
    }
    points.push(next);
  }
  const at = (s) => {
    const scaled = Math.max(0, s) * count;
    const i = Math.min(count - 1, Math.floor(scaled));
    const u = Math.min(1, scaled - i); // 0..1 within this hop
    const e = easeInOutCubic(u);
    const a = points[i];
    const b = points[i + 1];
    return {
      x: a.x + (b.x - a.x) * e,
      y: a.y + (b.y - a.y) * e - Math.sin(Math.PI * u) * HOP_HEIGHT,
    };
  };
  const length = points.slice(1).reduce((sum, p, i) => sum + distance(points[i], p), 0);
  return { to: points[count], path: { length, at, hops: count } };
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

/**
 * A loop or zigzag that stays on screen: try both directions, else a plain glide. Every
 * other kind is a straight line (spins and zips only differ in timing and rotation).
 */
export function planFlight(kind, from, to, range) {
  const detour = kind === 'loop' || kind === 'zigzag';
  if (!detour || !range) return { kind, path: buildPath(kind, from, to) };
  for (const side of [1, -1]) {
    const path = kind === 'loop' ? buildPath('loop', from, to, side) : buildZigzag(from, to, side);
    if (pathInside(path, range)) return { kind, path };
  }
  return { kind: 'glide', path: buildPath('glide', from, to) };
}

const clamp = (x, lo, hi) => Math.min(hi, Math.max(lo, x));

/** How long a flight takes, in ms. `hops` only matters for a burst. */
export function flightDuration(kind, pathLength, speed = 'normal', hops = 3) {
  const pps = (SPEEDS[speed] ?? SPEEDS.normal).pxPerSec;
  switch (kind) {
    case 'zip': // edge to edge: very quick
      return clamp((pathLength / (pps * 2.6)) * 1000, 380, 1100);
    case 'loop':
    case 'zigzag':
      return clamp((pathLength / pps) * 1000, 1000, 5000);
    case 'spin': // long enough to see the spin
      return clamp((pathLength / pps) * 1000, 800, 2600);
    case 'burst': // each hop a quick beat
      return clamp((pathLength / (pps * 0.8)) * 1000, hops * 220, hops * 520);
    case 'flee': // a gentle drift: slow enough that a cursor can still catch him
      return clamp((pathLength / (pps * 0.35)) * 1000, 700, 2200);
    case 'home': // straight back, briskly, whatever the speed setting
    case 'float':
      return clamp(pathLength / 1.6, 350, 900);
    default:
      return clamp((pathLength / pps) * 1000, 450, 5000);
  }
}

const snap = easeSnap(1);
const snapHard = easeSnap(1.5);
const linear = (t) => t;

export function easingFor(kind) {
  switch (kind) {
    case 'zip':
      return snapHard;
    case 'burst': // the path eases each hop itself
      return linear;
    case 'flee':
    case 'home':
    case 'float':
      return easeInOutCubic;
    default:
      return snap;
  }
}

/** How far the art has spun by progress `t` (0..1) of a spin: whole turns, so it ends upright. */
export const spinDegrees = (turns, t) => turns * 360 * easeInOutCubic(Math.min(1, Math.max(0, t)));

/** Lean into the direction of travel: -MAX..MAX degrees from horizontal velocity. */
export const MAX_TILT = 28;
export function tiltDegrees(vx, referenceSpeed = 900) {
  return clamp(vx / referenceSpeed, -1, 1) * MAX_TILT;
}

/** Length of the speed trail behind him, in px (none when he's nearly still). */
export const MAX_TRAIL = 240;
export function trailLength(speed) {
  return speed < 120 ? 0 : Math.min(MAX_TRAIL, Math.round(speed * 0.18));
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
