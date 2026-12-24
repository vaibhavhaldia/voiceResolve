import test from 'node:test';
import assert from 'node:assert/strict';
import { VoiceApi, mediaUrl } from '../src/api.ts';

const token = 'a'.repeat(43);
const id = 'b'.repeat(32);

test('accepts local LiveKit origins and rejects remote or crafted URLs', () => {
  assert.equal(mediaUrl('ws://127.0.0.1:7880'), 'ws://127.0.0.1:7880');
  for (const url of ['wss://example.com', 'ws://127.0.0.1:7880@evil.com', 'ws://localhost:0', 'ws://localhost:99999', 'ws://localhost:7880/path']) {
    assert.throws(() => mediaUrl(url), /local LiveKit/);
  }
});

test('uses tenant-scoped versioned endpoints and only transmits the bearer in headers', async t => {
  const responses = [
    { tenant_id: 'commerce', principal_id: 'customer-1', role: 'customer', customer_id: 'CUST-001' },
    { session_id: id, room: 'room', token: 'participant-token', url: 'ws://127.0.0.1:7880', mode: 'conversation' },
    { session_id: id, state: 'ended', turns: [], sequence: 1, summary: {} },
  ];
  const requests = [];
  t.mock.method(globalThis, 'fetch', async (url, options) => {
    requests.push({ url, ...options });
    return Response.json(responses.shift());
  });
  const api = new VoiceApi('commerce', token);
  assert.equal((await api.identity()).principal_id, 'customer-1');
  assert.equal((await api.start()).token, 'participant-token');
  await api.stop(id);
  assert.deepEqual(requests.map(request => [request.method, request.url, request.body]), [
    ['GET', 'http://127.0.0.1:8765/v1/tenants/commerce/me', undefined],
    ['POST', 'http://127.0.0.1:8765/v1/tenants/commerce/voice/sessions', '{"mode":"conversation"}'],
    ['DELETE', `http://127.0.0.1:8765/v1/tenants/commerce/voice/sessions/${id}`, undefined],
  ]);
  for (const request of requests) assert.equal(request.headers.Authorization, `Bearer ${token}`);
});

test('rejects malformed credentials and surfaces denied authentication', async t => {
  assert.throws(() => new VoiceApi('../fintech', token), /valid tenant/);
  assert.throws(() => new VoiceApi('commerce', 'invalid'), /access token/);
  t.mock.method(globalThis, 'fetch', async () => new Response('', { status: 401 }));
  await assert.rejects(new VoiceApi('commerce', token).identity(), /Access denied/);
});

test('releases provisioned session if returned media URL violates local policy', async t => {
  const methods = [];
  t.mock.method(globalThis, 'fetch', async (_url, options) => {
    methods.push(options.method);
    return Response.json(options.method === 'POST'
      ? { session_id: id, room: 'room', token: 'token', url: 'wss://external.example', mode: 'conversation' }
      : { state: 'ended' });
  });
  await assert.rejects(new VoiceApi('commerce', token).start(), /local LiveKit/);
  assert.deepEqual(methods, ['POST', 'DELETE']);
});


test('loads scoped history and obtains the final authoritative snapshot from DELETE', async t => {
  const call = { session_id: id, state: 'ended', turns: [{ text: 'Check order' }], sequence: 8, summary: { outcome: 'verified_answer' } };
  const requests = [];
  t.mock.method(globalThis, 'fetch', async (url, options) => {
    requests.push([url, options.method, options.body]);
    return Response.json(url.includes('?limit=') ? { items: [call] } : options.method === 'POST'
      ? { session_id: id, room: 'room', token: 'session-token', url: 'ws://127.0.0.1:7880', mode: 'business' } : call);
  });
  const api = new VoiceApi('commerce', token);
  await api.start('business');
  assert.equal((await api.status(id)).sequence, 8);
  assert.equal((await api.stop(id)).summary.outcome, 'verified_answer');
  assert.equal((await api.history(50))[0].session_id, id);
  assert.equal(requests[0][2], '{"mode":"business"}');
  assert.match(requests[3][0], /voice\/sessions\?limit=50&offset=50$/);
});


test('a previously running gateway cannot silently turn a business call into a generic call', async t => {
  const methods = [];
  t.mock.method(globalThis, 'fetch', async (_url, options) => {
    methods.push(options.method);
    return Response.json(options.method === 'POST'
      ? { session_id: id, room: 'room', token: 'token', url: 'ws://127.0.0.1:7880' }
      : { state: 'ended' });
  });
  await assert.rejects(new VoiceApi('commerce', token).start('business'), /Restart the updated local voice gateway/);
  assert.deepEqual(methods, ['POST', 'DELETE']);
});
