// Client for the Herbie backend. Runs in the Electron main process only: the renderer
// reaches it through IPC with a fixed list of routes, so it never talks to the network.

export const BASE_URL = process.env.HERBIE_URL ?? 'http://127.0.0.1:8765';

// The oldest backend this app works with (backend/herbie/api.py: API_VERSION; a test keeps
// them equal). An older one is reported as "outdated" instead of failing silently.
export const REQUIRED_API_VERSION = 4;

/** Why the app can't talk to the backend. */
export const PROBLEMS = Object.freeze({
  unreachable: 'unreachable', // nothing answering on the port
  outdated: 'outdated', //       answering, but an older version without what the app needs
  stream: 'stream', //           current version, but the live /ws connection won't open
});

/** Read /health: { up, apiVersion }. A backend from before versions reports apiVersion 0. */
export async function probeHealth(baseUrl, fetchImpl = globalThis.fetch, timeoutMs = 1500) {
  try {
    const res = await fetchImpl(`${baseUrl}/health`, { signal: AbortSignal.timeout(timeoutMs) });
    if (!res.ok) return { up: false, apiVersion: 0 };
    const data = await res.json().catch(() => ({}));
    return { up: true, apiVersion: Number(data?.api_version) || 0 };
  } catch {
    return { up: false, apiVersion: 0 };
  }
}

// The only backend calls the renderer may make: [method, path, allowed query params].
// `{id}` in a path is filled from params.id. Params must be non-negative integers.
export const ROUTES = Object.freeze({
  current: ['GET', '/session/current'],
  recent: ['GET', '/subjects/recent'],
  start: ['POST', '/session/start'],
  pause: ['POST', '/session/pause'],
  resume: ['POST', '/session/resume'],
  end: ['POST', '/session/end'],
  recover: ['POST', '/session/recovery'],
  statsSummary: ['GET', '/stats/summary', ['subject_days']],
  history: ['GET', '/stats/history', ['limit', 'offset']],
  editSession: ['PATCH', '/sessions/{id}'],
  deleteSession: ['DELETE', '/sessions/{id}'],
  settings: ['GET', '/settings'],
  saveSettings: ['PUT', '/settings'],
  chat: ['POST', '/chat'],
  chatConfirm: ['POST', '/chat/confirm'],
  chatHistory: ['GET', '/chat/history'],
  chatStatus: ['GET', '/chat/status'],
  tasks: ['GET', '/tasks', ['status']],
  taskDone: ['POST', '/tasks/{id}/done'],
});

// Query params are non-negative integers, unless listed here with their allowed words.
export const ENUM_PARAMS = Object.freeze({ status: ['open', 'done', 'all'] });

// A local model can take a while (a cold start loads gigabytes), so chat gets longer than
// the default. Everything else is a quick local call.
export const ROUTE_TIMEOUTS_MS = Object.freeze({ chat: 120_000, chatConfirm: 120_000 });

export function routeFor(name) {
  if (!Object.hasOwn(ROUTES, name)) throw new Error(`Unknown backend route: ${name}`);
  return ROUTES[name];
}

function queryParam(key, value) {
  if (Object.hasOwn(ENUM_PARAMS, key)) {
    if (!ENUM_PARAMS[key].includes(value)) throw new Error(`Bad ${key}: ${value}`);
    return value;
  }
  return intParam(value, key);
}

function intParam(value, what) {
  if (!Number.isSafeInteger(value) || value < 0) throw new Error(`Bad ${what}: ${value}`);
  return String(value);
}

/** Method and URL path (with query) for a named route. Throws on anything off-list. */
export function buildRequest(name, params = {}) {
  const [method, template, allowed = []] = routeFor(name);
  let path = template;
  if (template.includes('{id}')) path = template.replace('{id}', intParam(params.id, 'id'));
  const query = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (key === 'id' && template.includes('{id}')) continue;
    if (!allowed.includes(key)) throw new Error(`Route ${name} takes no parameter ${key}`);
    if (value !== undefined && value !== null) query.set(key, queryParam(key, value));
  }
  const qs = query.toString();
  return { method, path: qs ? `${path}?${qs}` : path };
}

export function wsUrl(baseUrl) {
  return baseUrl.replace(/^http/, 'ws') + '/ws';
}

export class BackendClient {
  constructor({
    baseUrl = BASE_URL,
    onEvent = () => {},
    fetchImpl = globalThis.fetch,
    WebSocketImpl = globalThis.WebSocket,
    retryMs = 2000,
    timeoutMs = 5000,
  } = {}) {
    Object.assign(this, { baseUrl, onEvent, fetchImpl, WebSocketImpl, retryMs, timeoutMs });
    this.ws = null;
    this.connected = false;
    this.stopped = false;
    this.retryTimer = null;
    this.attempt = 0; // bumped per connect(), so a slow diagnosis can't report stale news
    this.reported = null; // last connection state sent to onEvent
  }

  /** Why we can't connect right now: one of PROBLEMS. */
  async diagnose() {
    const { up, apiVersion } = await probeHealth(this.baseUrl, this.fetchImpl);
    if (!up) return PROBLEMS.unreachable;
    return apiVersion < REQUIRED_API_VERSION ? PROBLEMS.outdated : PROBLEMS.stream;
  }

  /** Call a named route. Resolves to { ok, status, data } or { ok: false, error }. */
  async call(name, body, params) {
    const { method, path } = buildRequest(name, params ?? {});
    const hasBody = body !== undefined && body !== null; // IPC may turn undefined into null
    try {
      const res = await this.fetchImpl(this.baseUrl + path, {
        method,
        headers: hasBody ? { 'content-type': 'application/json' } : {},
        body: hasBody ? JSON.stringify(body) : undefined,
        signal: AbortSignal.timeout(ROUTE_TIMEOUTS_MS[name] ?? this.timeoutMs),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) return { ok: false, status: res.status, error: describeError(data) };
      return { ok: true, status: res.status, data };
    } catch {
      return { ok: false, status: 0, error: "Can't reach the backend." };
    }
  }

  /** Open the event stream; reconnects until stop(). Each (re)connect starts with hello. */
  connect() {
    if (this.stopped) return;
    const attempt = ++this.attempt;
    let ws;
    try {
      ws = new this.WebSocketImpl(wsUrl(this.baseUrl));
    } catch {
      this.#lost(attempt);
      return;
    }
    this.ws = ws;
    ws.onopen = () => {
      this.connected = true;
      this.#report(true, null);
    };
    ws.onmessage = (e) => {
      try {
        this.onEvent(JSON.parse(e.data));
      } catch {
        // ignore malformed messages
      }
    };
    ws.onclose = () => {
      if (this.ws !== ws) return;
      this.ws = null;
      this.#lost(attempt);
    };
    ws.onerror = () => {}; // onclose follows
  }

  stop() {
    this.stopped = true;
    clearTimeout(this.retryTimer);
    const ws = this.ws;
    this.ws = null;
    ws?.close();
  }

  /** The stream is down (or never came up): work out why, tell the app, retry. */
  #lost(attempt) {
    this.connected = false;
    this.diagnose().then((problem) => {
      // Skip if we stopped, or already moved on to a newer attempt / reconnected.
      if (this.stopped || this.attempt !== attempt || this.connected) return;
      this.#report(false, problem);
    });
    this.#scheduleRetry();
  }

  /** Send a connection event when (connected, problem) changed, including the first one. */
  #report(connected, problem) {
    const key = `${connected}:${problem}`;
    if (this.reported === key) return;
    this.reported = key;
    this.onEvent({ type: 'connection', connected, problem });
  }

  #scheduleRetry() {
    if (this.stopped) return;
    clearTimeout(this.retryTimer);
    this.retryTimer = setTimeout(() => this.connect(), this.retryMs);
  }
}

function describeError(data) {
  const detail = data?.detail;
  if (typeof detail === 'string') return detail;
  if (Array.isArray(detail)) return detail.map((d) => d.msg ?? String(d)).join('; ');
  return 'Something went wrong.';
}
