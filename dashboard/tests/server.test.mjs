import test from 'node:test';
import assert from 'node:assert/strict';
import { login, identity, logout, dashboard, saveSettings, recording, handle, localOrigin } from '../lib/server.ts';

const token = 'b'.repeat(43);
const origin = 'http://127.0.0.1:3000';
const admin = { tenant_id: 'commerce', principal_id: 'admin', role: 'tenant_admin', customer_id: null };
const id = '01c81bd3-6b44-4a77-8ff3-5b71d119715a';
function req(path, method = 'GET', body, cookie, source = origin) {
  return new Request(origin + path, { method, headers: { Host: '127.0.0.1:3000', Origin: source,
    ...(body ? { 'Content-Type': 'application/json' } : {}), ...(cookie ? { Cookie: cookie } : {}) }, body: body ? JSON.stringify(body) : undefined });
}
function mockBackend(t, actor = admin) {
  const calls = [];
  t.mock.method(globalThis, 'fetch', async (url, options) => {
    calls.push({ url, options });
    if (url.endsWith('/me')) return Response.json(actor);
    if (url.endsWith('/recording/audio')) return new Response('RIFF', { headers: { 'content-type': 'audio/wav' } });
    if (url.includes('/admin/voice/live')) return Response.json({ active: [], active_count: 0 });
    return Response.json({ tenant_id: 'commerce', items: [] });
  });
  return calls;
}
async function signIn() {
  const response = await handle(() => login(req('/api/session', 'POST', { tenant: 'commerce', token })));
  assert.equal(response.status, 200);
  const cookie = response.headers.get('set-cookie');
  assert.match(cookie, /HttpOnly/); assert.match(cookie, /SameSite=Strict/);
  assert.ok(!cookie.includes(token)); assert.ok(!(await response.text()).includes(token));
  return cookie.split(';')[0];
}

test('opaque session authenticates admin and never exposes backend token', async t => {
  const calls = mockBackend(t);
  const cookie = await signIn();
  const who = await handle(() => identity(req('/api/session', 'GET', undefined, cookie)));
  assert.deepEqual(await who.json(), { tenant_id: 'commerce', principal_id: 'admin', role: 'tenant_admin' });
  const response = await handle(() => dashboard(req('/api/dashboard?tenant=fintech', 'GET', undefined, cookie)));
  assert.equal(response.status, 200); assert.ok(!(await response.text()).includes(token));
  for (const call of calls) {
    assert.ok(call.url.includes('/tenants/commerce/')); assert.equal(call.options.headers.Authorization, `Bearer ${token}`);
  }
  const out = await handle(async () => logout(req('/api/session', 'DELETE', undefined, cookie)));
  assert.match(out.headers.get('set-cookie'), /Max-Age=0/);
  assert.equal((await handle(() => identity(req('/api/session', 'GET', undefined, cookie)))).status, 401);
});

test('customer login and cross-origin or unauthenticated changes are denied', async t => {
  mockBackend(t, { ...admin, role: 'customer' });
  assert.equal((await handle(() => login(req('/api/session', 'POST', { tenant: 'commerce', token })))).status, 403);
  assert.equal((await handle(() => login(req('/api/session', 'POST', { tenant: 'commerce', token }, undefined, 'http://evil.test')))).status, 403);
  assert.equal((await handle(() => saveSettings(req('/api/settings', 'PUT', { orders_enabled: false })))).status, 401);
  assert.equal((await handle(() => dashboard(new Request('http://evil.test/api/dashboard', { headers: { Host: 'evil.test:3000' } })))).status, 403);
});

test('every protected action rechecks admin identity and revocation', async t => {
  const actor = { ...admin }; const calls = mockBackend(t, actor);
  const cookie = await signIn();
  const denied = await handle(() => saveSettings(req('/api/settings', 'PUT', { orders_enabled: false }, cookie, 'http://evil.test')));
  assert.equal(denied.status, 403);
  const ok = await handle(() => saveSettings(req('/api/settings', 'PUT', { business_enabled: true, orders_enabled: false, refunds_enabled: true }, cookie)));
  assert.equal(ok.status, 200);
  assert.ok(calls.some(c => c.url.endsWith('/tenants/commerce/admin/settings') && c.options.method === 'PUT'));
  const audio = await handle(() => recording(req('/api/recordings/' + id, 'GET', undefined, cookie), id));
  assert.equal(audio.headers.get('content-type'), 'audio/wav'); assert.equal(await audio.text(), 'RIFF');
  assert.equal(audio.headers.get('cache-control'), 'private, no-store');
  assert.equal((await handle(() => recording(req('/api/recordings/bad', 'GET', undefined, cookie), '../fintech'))).status, 404);
  actor.role = 'support_agent';
  assert.equal((await handle(() => recording(req('/api/recordings/' + id, 'GET', undefined, cookie), id))).status, 403);
  assert.equal((await handle(() => identity(req('/api/session', 'GET', undefined, cookie)))).status, 401);
});

test('server refuses non-local upstream origins', () => {
  const old = process.env.VOICE_ADMIN_BUSINESS_URL;
  try {
    process.env.VOICE_ADMIN_BUSINESS_URL = 'https://example.invalid/api'; assert.throws(() => localOrigin('business'), /local backend/);
    process.env.VOICE_ADMIN_BUSINESS_URL = 'http://127.0.0.1:8000'; assert.equal(localOrigin('business'), 'http://127.0.0.1:8000');
  } finally { if (old === undefined) delete process.env.VOICE_ADMIN_BUSINESS_URL; else process.env.VOICE_ADMIN_BUSINESS_URL = old; }
});
