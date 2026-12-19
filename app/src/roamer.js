// The roaming state machine. All side effects (moving the window, the cursor, timers,
// frames) are injected, so tests drive it with fake time. See roam.js for the maths.
//
// Rules, in one place:
//  - He only roams while roaming is on AND the renderer says nothing is going on
//    (`setAllowed(true)`): no session, no chat box, no panel, no bubble, no reminder.
//  - The moment that stops being true he flies straight home.
//  - Home is where the user last dropped him. Roaming never changes it.
//  - He never lingers within AVOID_RADIUS of a resting cursor; a cursor that is *moving*
//    (someone coming to click him) is allowed to reach him.

import {
  allowedRange,
  AVOID_RADIUS,
  buildBurst,
  clampPoint,
  planFlight,
  CURSOR_CALM_PX_PER_S,
  distance,
  distanceToBox,
  easingFor,
  fleeTarget,
  flightDuration,
  isOver,
  nextDelayMs,
  pickKind,
  pickTarget,
  pickZipTarget,
  spinDegrees,
} from './roam.js';

const WATCH_MS = 250; // how often a parked, roamed-away Herbie checks on the cursor
const FLEE_COOLDOWN_MS = 1200;

export class Roamer {
  /**
   * @param {object} deps
   * @param {object} deps.adapter  getOrigin() setOrigin(p) setCompact(on) area() cursor()
   *                               send(msg) clickThrough(over) clampHome(p)
   * @param {() => {w:number,h:number}} deps.size  his box
   * @param {(fn: Function, ms: number) => () => void} deps.schedule  returns a canceller
   * @param {{start(fn: Function): void, stop(): void}} deps.frames  ~60 fps while flying
   * @param {() => number} deps.now
   * @param {() => number} [deps.rng]
   * @param {{x:number,y:number}} deps.home
   * @param {{enabled:boolean,speed:string}} deps.settings
   * @param {(home: {x:number,y:number}) => void} [deps.onHomeChange]
   * @param {(rng: () => number) => number} [deps.delay]  ms until the next trip (default 5-15 s)
   */
  constructor(deps) {
    this.d = deps;
    this.rng = deps.rng ?? Math.random;
    this.home = deps.home;
    this.settings = deps.settings;
    this.allowed = false;
    this.flight = null;
    this.compact = false;
    this.floated = false;
    this.over = false;
    this.dirty = false; // a flight happened since click-through was last handed back
    this.cancelRoam = null;
    this.cancelWatch = null;
    this.lastFleeAt = -Infinity;
    this.cursorSample = null;
    this.cursorSpeed = 0;
    this.waiting = []; // run when he next arrives home
    this.lastKind = null; // so the same trick doesn't come up twice in a row
  }

  // ------------------------------------------------------------ queries

  get flying() {
    return this.flight !== null;
  }

  get active() {
    return this.settings.enabled && this.allowed && !this.floated;
  }

  atHome() {
    return distance(this.d.adapter.getOrigin(), this.home) < 2;
  }

  // ------------------------------------------------------------ inputs

  configure(settings) {
    this.settings = settings;
    if (!this.active) {
      this.#cancelTimers();
      if (!this.atHome() || this.flying) this.goHome();
      return;
    }
    this.#refresh();
  }

  /** The renderer's verdict: is it quiet enough for him to wander? */
  setAllowed(allowed) {
    if (allowed === this.allowed) return;
    this.allowed = allowed;
    if (this.active) {
      this.#refresh();
    } else if (!this.floated) {
      this.#cancelTimers();
      this.goHome();
    }
  }

  setHome(origin) {
    this.home = origin;
    this.d.onHomeChange?.(origin);
  }

  /** Halt wherever he is (a click or a drag grabbed him). */
  stop() {
    if (!this.flight) return;
    this.d.frames.stop();
    this.flight = null;
    this.#announce(false, 0, 0);
    if (this.active) this.#refresh();
  }

  dragStarted() {
    this.#cancelTimers();
    this.stop();
  }

  /** Dropped somewhere: that's home now (kept where the full window fits). */
  dragEnded() {
    const { adapter } = this.d;
    const spot = adapter.clampHome(adapter.getOrigin());
    this.setHome(spot);
    if (this.compact) {
      adapter.setOrigin(spot);
      adapter.setCompact(false);
      this.compact = false;
    }
    this.#refresh();
  }

  /** Reset position: put home, and him, at `origin`. */
  moveHome(origin) {
    this.stop();
    this.setHome(origin);
    this.goHome();
  }

  // ------------------------------------------------------------ going places

  /** Fly straight home, then run `done` (and expand the window if roaming isn't active). */
  goHome(done) {
    if (done) this.waiting.push(done);
    this.#cancelTimers();
    if (this.flight) {
      this.d.frames.stop();
      this.flight = null;
    }
    if (this.atHome()) {
      this.#arrivedHome();
      return;
    }
    this.#fly('home', this.home, () => this.#arrivedHome());
  }

  /** A reminder needs him: home first, then out to `origin` (where the window fits). */
  floatOver(origin) {
    this.floated = true;
    this.#cancelTimers();
    this.goHome(() => this.#fly('float', origin, () => {}));
  }

  floatBack() {
    if (!this.floated) return;
    this.floated = false;
    this.goHome(() => this.#refresh());
  }

  #arrivedHome() {
    this.#announce(false, 0, 0);
    // Compact only while roaming; at home he gets the full window back (panel, chat...).
    if (this.compact && !this.active) {
      this.d.adapter.setCompact(false);
      this.compact = false;
    }
    const callbacks = this.waiting.splice(0);
    for (const fn of callbacks) fn();
    if (this.active) this.#refresh();
  }

  // ------------------------------------------------------------ roaming

  #refresh() {
    if (!this.active || this.flight) return;
    this.cancelRoam?.();
    this.cancelRoam = this.d.schedule(
      () => this.#startRoam(),
      (this.d.delay ?? nextDelayMs)(this.rng),
    );
    this.#watch();
  }

  #cancelTimers() {
    this.cancelRoam?.();
    this.cancelWatch?.();
    this.cancelRoam = this.cancelWatch = null;
  }

  #context() {
    const size = this.d.size();
    return {
      size,
      range: allowedRange(this.d.adapter.area(), size),
      from: this.d.adapter.getOrigin(),
      cursor: this.d.adapter.cursor(),
      rng: this.rng,
    };
  }

  #startRoam() {
    this.cancelRoam = null;
    if (!this.active || this.flight) return;
    const ctx = this.#context();
    const kind = pickKind(this.rng, this.settings.speed, this.lastKind);
    let to;
    let path;
    let flown = kind;
    if (kind === 'burst') {
      ({ to, path } = buildBurst(ctx));
    } else {
      to = kind === 'zip' ? pickZipTarget(ctx) : pickTarget(ctx);
      // Loops and zigzags that would leave the screen become glides.
      ({ kind: flown, path } = planFlight(kind, ctx.from, to, ctx.range));
    }
    this.lastKind = flown;
    this.#ensureCompact();
    this.#fly(flown, to, () => this.#landed(), path, {
      turns: flown === 'spin' ? (this.rng() < 0.3 ? 2 : 1) : 0,
    });
  }

  #landed() {
    this.#announce(false, 0, 0);
    this.#refresh();
  }

  #ensureCompact() {
    if (this.compact) return;
    this.d.adapter.setCompact(true); // keeps his screen position; frees the top of the screen
    this.compact = true;
  }

  /** While parked away from home: drift off if the cursor has settled on top of him. */
  #watch() {
    this.cancelWatch?.();
    this.cancelWatch = this.d.schedule(() => {
      this.cancelWatch = null;
      if (!this.active) return;
      if (!this.flight && !this.atHome()) this.#maybeFlee();
      if (!this.flight && !this.atHome()) this.#watch();
    }, WATCH_MS);
  }

  #sampleCursor(cursor) {
    const t = this.d.now();
    if (this.cursorSample && t > this.cursorSample.t) {
      const speed = (distance(cursor, this.cursorSample.p) / (t - this.cursorSample.t)) * 1000;
      this.cursorSpeed = speed;
    }
    this.cursorSample = { p: cursor, t };
  }

  #maybeFlee() {
    const ctx = this.#context();
    if (!ctx.cursor) return false;
    this.#sampleCursor(ctx.cursor);
    const near = distanceToBox(ctx.cursor, ctx.from, ctx.size) < AVOID_RADIUS;
    const calm = this.cursorSpeed < CURSOR_CALM_PX_PER_S;
    if (!near || !calm || this.d.now() - this.lastFleeAt < FLEE_COOLDOWN_MS) return false;
    this.lastFleeAt = this.d.now();
    this.#ensureCompact();
    this.#fly('flee', fleeTarget(ctx), () => this.#landed());
    return true;
  }

  // ------------------------------------------------------------ flying

  #fly(kind, to, onDone, plannedPath, { turns = 0 } = {}) {
    this.dirty = true;
    const from = this.d.adapter.getOrigin();
    const path = plannedPath ?? planFlight(kind, from, to, null).path;
    this.flight = {
      kind,
      from,
      to,
      path,
      onDone,
      start: this.d.now(),
      duration: flightDuration(kind, path.length, this.settings.speed, path.hops),
      ease: easingFor(kind),
      turns,
      // Snappy flights swing past the target: keep that on screen. (Home, float and flee
      // are gentle and end exactly where asked.)
      range: ['home', 'float', 'flee'].includes(kind)
        ? null
        : allowedRange(this.d.adapter.area(), this.d.size()),
      last: { p: from, t: this.d.now() },
    };
    this.d.frames.start(() => this.tick());
  }

  /** One animation frame (~60 fps while flying; nothing runs otherwise). */
  tick() {
    const f = this.flight;
    if (!f) return;
    const now = this.d.now();
    const t = Math.min(1, (now - f.start) / f.duration);
    const raw = t >= 1 ? f.to : f.path.at(f.ease(t));
    const pos = f.range ? clampPoint(f.range, raw) : raw;
    const p = { x: Math.round(pos.x), y: Math.round(pos.y) };
    this.d.adapter.setOrigin(p);

    const dt = Math.max(1, now - f.last.t);
    const vx = ((p.x - f.last.p.x) / dt) * 1000;
    const vy = ((p.y - f.last.p.y) / dt) * 1000;
    f.last = { p, t: now };

    // A hand-eye problem for the user: he moves, the cursor doesn't, so the page gets no
    // mouse events. Decide click-through from the real cursor position every frame.
    const cursor = this.d.adapter.cursor();
    const size = this.d.size();
    const over = cursor ? isOver(cursor, p, size) : false;
    if (over !== this.over) {
      this.over = over;
      this.d.adapter.clickThrough(over);
    }
    this.#announce(t < 1, vx, vy, f.turns ? spinDegrees(f.turns, t) : 0);

    if (t >= 1) {
      this.d.frames.stop();
      this.flight = null;
      f.onDone();
      return;
    }
    // Mid-flight: ease away from a cursor that has parked on his path.
    if (cursor && !['home', 'float', 'flee'].includes(f.kind)) {
      this.#sampleCursor(cursor);
      const near = distanceToBox(cursor, p, size) < AVOID_RADIUS;
      const calm = this.cursorSpeed < CURSOR_CALM_PX_PER_S;
      if (near && calm && now - this.lastFleeAt >= FLEE_COOLDOWN_MS) {
        this.lastFleeAt = now;
        const ctx = this.#context();
        this.#fly('flee', fleeTarget({ ...ctx, from: p }), () => this.#landed());
      }
    }
  }

  /** `rot`: degrees the art has spun so far (a spin trick), on top of the tilt. */
  #announce(moving, vx, vy, rot = 0) {
    this.d.adapter.send({ type: 'roam', moving, vx, vy, rot, over: this.over });
    if (!moving && this.dirty) {
      this.dirty = false;
      this.d.adapter.clickThrough(this.over); // settle click-through for where he ended up
    }
  }
}
