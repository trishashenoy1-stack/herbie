import assert from 'node:assert/strict';
import { test } from 'node:test';

import { BackendClient, ROUTES, routeFor, wsUrl } from '../src/backend.js';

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

test('event stream: connection events, messages, reconnect', async () => {
  FakeSocket.all = [];
  const events = [];
  const client = new BackendClient({
    baseUrl: 'http://x',
    WebSocketImpl: FakeSocket,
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
    events.map((e) => e.type + (e.connected === undefined ? '' : `:${e.connected}`)),
    // stop() is deliberate, so it doesn't report a lost connection
    ['connection:true', 'hello', 'connection:false', 'connection:true'],
  );
  await new Promise((r) => setTimeout(r, 20));
  assert.equal(FakeSocket.all.length, 2, 'no reconnect after stop');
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
