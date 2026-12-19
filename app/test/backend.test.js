import assert from 'node:assert/strict';
import { test } from 'node:test';

import {
  BackendClient,
  probeHealth,
  REQUIRED_API_VERSION,
  ROUTES,
  routeFor,
  wsUrl,
} from '../src/backend.js';

test('only allow-listed routes', () => {
  assert.deepEqual(routeFor('start'), ['POST', '/session/start']);
  assert.throws(() => routeFor('constructor'), /Unknown/);
  assert.throws(() => routeFor('../admin'), /Unknown/);
  assert.ok(Object.isFrozen(ROUTES));
});

test('ws url', () => {
  assert.equal(wsUrl('http://127.0.0.1:8765'), 'ws://127.0.0.1:8765/ws');
});

function fakeFetch(status, data) {
  const calls = [];
  const impl = async (url, init) => {
    calls.push({ url, init });
    return { ok: status < 400, status, json: async () => data };
  };
  return { calls, impl };
}

test('call sends JSON and returns data', async () => {
  const f = fakeFetch(201, { session: { id: 1 } });
  const client = new BackendClient({ baseUrl: 'http://x', fetchImpl: f.impl });
  const res = await client.call('start', { subject: 'ODE' });
  assert.deepEqual(res, { ok: true, status: 201, data: { session: { id: 1 } } });
  assert.equal(f.calls[0].url, 'http://x/session/start');
  assert.equal(f.calls[0].init.method, 'POST');
  assert.equal(f.calls[0].init.body, '{"subject":"ODE"}');
});

test('call surfaces backend error messages', async () => {
  const conflict = new BackendClient({
    fetchImpl: fakeFetch(409, { detail: 'Already paused.' }).impl,
  });
  assert.deepEqual(await conflict.call('pause'), {
    ok: false,
    status: 409,
    error: 'Already paused.',
  });
  const invalid = new BackendClient({
    fetchImpl: fakeFetch(422, { detail: [{ msg: 'too short' }, { msg: 'bad mode' }] }).impl,
  });
  assert.equal((await invalid.call('start', {})).error, 'too short; bad mode');
});

test('call reports an unreachable backend', async () => {
  const client = new BackendClient({
    fetchImpl: async () => {
      throw new TypeError('fetch failed');
    },
  });
  const res = await client.call('current');
  assert.equal(res.ok, false);
  assert.match(res.error, /reach the backend/);
});

class FakeSocket {
  static all = [];
  constructor(url) {
    this.url = url;
    FakeSocket.all.push(this);
  }
  close() {
    this.onclose?.();
  }
}

const healthFetch = (health) => async () => {
  if (health === null) throw new TypeError('fetch failed'); // nothing listening
  return { ok: true, status: 200, json: async () => health };
};

test('event stream: connection events, messages, reconnect', async () => {
  FakeSocket.all = [];
  const events = [];
  const client = new BackendClient({
    baseUrl: 'http://x',
    WebSocketImpl: FakeSocket,
    fetchImpl: healthFetch({ status: 'ok', api_version: REQUIRED_API_VERSION }),
    retryMs: 5,
    onEvent: (e) => events.push(e),
  });
  client.connect();
  const first = FakeSocket.all[0];
  assert.equal(first.url, 'ws://x/ws');
  first.onopen();
  first.onmessage({ data: '{"type":"hello","session":null}' });
  first.onmessage({ data: 'not json' });
  first.onclose(); // backend restarted
  await new Promise((r) => setTimeout(r, 20));
  assert.equal(FakeSocket.all.length, 2);
  FakeSocket.all[1].onopen();
  client.stop();
  assert.deepEqual(
    events.map((e) => (e.type === 'connection' ? `${e.type}:${e.connected}:${e.problem}` : e.type)),
    ['connection:true:null', 'hello', 'connection:false:stream', 'connection:true:null'],
  );
  await new Promise((r) => setTimeout(r, 20));
  assert.equal(FakeSocket.all.length, 2, 'no reconnect after stop');
});

async function firstConnectionEvent(health) {
  FakeSocket.all = [];
  const events = [];
  const client = new BackendClient({
    baseUrl: 'http://x',
    WebSocketImpl: FakeSocket,
    fetchImpl: healthFetch(health),
    retryMs: 1000,
    onEvent: (e) => events.push(e),
  });
  client.connect();
  FakeSocket.all[0].onclose(); // never connected: the handshake failed
  await new Promise((r) => setTimeout(r, 10));
  client.stop();
  return events;
}

test('a backend that is down is reported on the very first failure', async () => {
  assert.deepEqual(await firstConnectionEvent(null), [
    { type: 'connection', connected: false, problem: 'unreachable' },
  ]);
});

test('an old backend (no api_version, no /ws) is reported as outdated', async () => {
  assert.deepEqual(await firstConnectionEvent({ status: 'ok' }), [
    { type: 'connection', connected: false, problem: 'outdated' },
  ]);
  const older = await firstConnectionEvent({ status: 'ok', api_version: REQUIRED_API_VERSION - 1 });
  assert.equal(older[0].problem, 'outdated');
});

test('a current backend whose stream fails is reported as a stream problem', async () => {
  const events = await firstConnectionEvent({ status: 'ok', api_version: REQUIRED_API_VERSION });
  assert.equal(events[0].problem, 'stream');
});

test('a newer backend is fine', async () => {
  const events = await firstConnectionEvent({
    status: 'ok',
    api_version: REQUIRED_API_VERSION + 1,
  });
  assert.equal(events[0].problem, 'stream'); // reachable and recent enough; only /ws failed
});

test('repeated failures report once, not on every retry', async () => {
  FakeSocket.all = [];
  const events = [];
  const client = new BackendClient({
    baseUrl: 'http://x',
    WebSocketImpl: FakeSocket,
    fetchImpl: healthFetch(null),
    retryMs: 5,
    onEvent: (e) => events.push(e),
  });
  client.connect();
  for (let i = 0; i < 4; i++) {
    FakeSocket.all.at(-1).onclose();
    await new Promise((r) => setTimeout(r, 15));
  }
  client.stop();
  assert.ok(FakeSocket.all.length >= 4);
  assert.equal(events.length, 1);
});

test('the version the app requires matches the backend it ships with', async () => {
  const { readFileSync } = await import('node:fs');
  const api = readFileSync(new URL('../../backend/herbie/api.py', import.meta.url), 'utf8');
  const match = api.match(/^API_VERSION = (\d+)/m);
  assert.ok(match, 'API_VERSION not found in backend/herbie/api.py');
  assert.equal(Number(match[1]), REQUIRED_API_VERSION);
});

test('probeHealth: down, old and current backends', async () => {
  assert.deepEqual(await probeHealth('http://x', healthFetch(null)), { up: false, apiVersion: 0 });
  assert.deepEqual(await probeHealth('http://x', healthFetch({ status: 'ok' })), {
    up: true,
    apiVersion: 0,
  });
  assert.deepEqual(await probeHealth('http://x', healthFetch({ status: 'ok', api_version: 3 })), {
    up: true,
    apiVersion: 3,
  });
  const notOk = async () => ({ ok: false, status: 500, json: async () => ({}) });
  assert.equal((await probeHealth('http://x', notOk)).up, false);
});

test('buildRequest fills ids and query params from the allow-list only', async () => {
  const { buildRequest } = await import('../src/backend.js');
  assert.deepEqual(buildRequest('deleteSession', { id: 7 }), {
    method: 'DELETE',
    path: '/sessions/7',
  });
  assert.deepEqual(buildRequest('history', { limit: 10, offset: 20 }), {
    method: 'GET',
    path: '/stats/history?limit=10&offset=20',
  });
  assert.equal(buildRequest('statsSummary', {}).path, '/stats/summary');
  assert.throws(() => buildRequest('deleteSession', {}), /Bad id/);
  assert.throws(() => buildRequest('deleteSession', { id: '7/../../x' }), /Bad id/);
  assert.throws(() => buildRequest('deleteSession', { id: -1 }), /Bad id/);
  assert.throws(() => buildRequest('history', { limit: 'all' }), /Bad limit/);
  assert.throws(() => buildRequest('history', { evil: 1 }), /no parameter evil/);
  assert.throws(() => buildRequest('pause', { id: 1 }), /no parameter id/);
});

test('null body is no body (IPC can turn undefined into null)', async () => {
  const f = fakeFetch(200, {});
  await new BackendClient({ fetchImpl: f.impl }).call('statsSummary', null, {});
  assert.equal(f.calls[0].init.body, undefined);
});

test('chat and task routes are on the allow-list, with strict params', async () => {
  const { buildRequest, ROUTE_TIMEOUTS_MS } = await import('../src/backend.js');
  assert.deepEqual(buildRequest('chat'), { method: 'POST', path: '/chat' });
  assert.deepEqual(buildRequest('chatConfirm'), { method: 'POST', path: '/chat/confirm' });
  assert.equal(buildRequest('chatHistory').path, '/chat/history');
  assert.equal(buildRequest('chatStatus').path, '/chat/status');
  assert.equal(buildRequest('tasks', { status: 'done' }).path, '/tasks?status=done');
  assert.equal(buildRequest('tasks').path, '/tasks');
  assert.equal(buildRequest('taskDone', { id: 4 }).path, '/tasks/4/done');
  // Words only from the fixed list; ids stay integers.
  assert.throws(() => buildRequest('tasks', { status: 'everything' }), /Bad status/);
  assert.throws(() => buildRequest('tasks', { status: '../x' }), /Bad status/);
  assert.throws(() => buildRequest('taskDone', { id: 'all' }), /Bad id/);
  assert.throws(() => buildRequest('chat', { q: 1 }), /no parameter q/);
  assert.throws(() => buildRequest('history', { limit: 'open' }), /Bad limit/);
  // Chat may take a while on a cold model; nothing else gets the long timeout.
  assert.ok(ROUTE_TIMEOUTS_MS.chat >= 60_000);
  assert.equal(ROUTE_TIMEOUTS_MS.pause, undefined);
});

test('chat calls wait longer than the default timeout', async () => {
  let signal;
  const client = new BackendClient({
    timeoutMs: 10,
    fetchImpl: async (_url, init) => {
      signal = init.signal;
      // Like real fetch, give up when the signal fires.
      await new Promise((resolve, reject) => {
        const timer = setTimeout(resolve, 60);
        init.signal.addEventListener('abort', () => {
          clearTimeout(timer);
          reject(init.signal.reason);
        });
      });
      return { ok: true, status: 200, json: async () => ({ reply: 'hi' }) };
    },
  });
  assert.equal((await client.call('chat', { message: 'hi' })).data.reply, 'hi');
  assert.equal(signal.aborted, false);
  assert.equal((await client.call('current')).ok, false); // 10 ms default: too slow
});
