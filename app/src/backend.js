// Client for the Herbie backend. Runs in the Electron main process only: the renderer
// reaches it through IPC with a fixed list of routes, so it never talks to the network.

export const BASE_URL = process.env.HERBIE_URL ?? 'http://127.0.0.1:8765';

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
});

export function routeFor(name) {
  if (!Object.hasOwn(ROUTES, name)) throw new Error(`Unknown backend route: ${name}`);
  return ROUTES[name];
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
    if (value !== undefined && value !== null) query.set(key, intParam(value, key));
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
        signal: AbortSignal.timeout(this.timeoutMs),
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
    let ws;
    try {
      ws = new this.WebSocketImpl(wsUrl(this.baseUrl));
    } catch {
      this.#scheduleRetry();
      return;
    }
    this.ws = ws;
    ws.onopen = () => this.#setConnected(true);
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
      this.#setConnected(false);
      this.#scheduleRetry();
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

  #setConnected(value) {
    if (this.connected === value) return;
    this.connected = value;
    this.onEvent({ type: 'connection', connected: value });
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
