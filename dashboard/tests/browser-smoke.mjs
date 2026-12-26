import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { dirname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { chromium } from 'playwright';

const root = resolve(dirname(fileURLToPath(import.meta.url)), '../..');
const credentials = JSON.parse(readFileSync(process.env.VOICE_ADMIN_SMOKE_CREDENTIALS ?? resolve(root, 'output/business/demo-access.json'), 'utf8')).credentials;
const token = (tenant, principal) => credentials.find(value => value.tenant_id === tenant && value.principal_id === principal).token;
const base = process.env.VOICE_ADMIN_SMOKE_BASE_URL ?? 'http://127.0.0.1:3000';
const parsed = new URL(base);
assert.equal(parsed.protocol, 'http:'); assert.ok(['127.0.0.1','localhost'].includes(parsed.hostname));
const browser = await chromium.launch({ headless: true });
const context = await browser.newContext({ viewport: { width: 1440, height: 960 } });
const page = await context.newPage();
const adminToken = token('commerce', 'admin');
const customerToken = token('commerce', 'customer-1');
const expectedActive = process.env.VOICE_ADMIN_SMOKE_ACTIVE_ID;
const expectedRecording = process.env.VOICE_ADMIN_SMOKE_RECORDING_ID;
const screenshot = process.env.VOICE_ADMIN_SMOKE_SCREENSHOT;
let original;

async function signIn(tenant, accessToken) {
  await page.getByLabel('Tenant', { exact: true }).fill(tenant);
  await page.getByLabel('Admin access token', { exact: true }).fill(accessToken);
  await page.getByRole('button', { name: 'Sign in', exact: true }).click();
}
async function state() {
  const response = await page.request.get(base + '/api/dashboard');
  assert.equal(response.status(), 200);
  const data = await response.json();
  assert.ok(!JSON.stringify(data).includes(adminToken));
  return data;
}
async function signOut() {
  await page.getByRole('button', { name: 'Sign out', exact: true }).click();
  await page.getByRole('heading', { name: 'Sign in', exact: true }).waitFor();
  assert.equal((await page.request.get(base + '/api/dashboard')).status(), 401);
}

try {
  await page.goto(base);
  await page.getByRole('heading', { name: 'Sign in' }).waitFor();
  await signIn('commerce', customerToken);
  await page.getByText('Tenant administrator access required.').waitFor();
  await signIn('commerce', adminToken);
  await page.getByRole('heading', { name: 'Overview', exact: true }).waitFor();
  await page.getByRole('heading', { name: 'Active calls', exact: true }).waitFor();
  const cookie = (await context.cookies()).find(item => item.name === 'vr_admin_session');
  assert.ok(cookie?.httpOnly); assert.equal(cookie.sameSite, 'Strict'); assert.notEqual(cookie.value, adminToken);
  const initial = await state();
  assert.equal(initial.settings.tenant_id, 'commerce');
  if (expectedActive) {
    await page.getByText(expectedActive.slice(0, 8), { exact: true }).waitFor();
    assert.ok(initial.voice.active.some(call => call.session_id === expectedActive));
  }
  if (screenshot) await page.screenshot({ path: screenshot, fullPage: true });
  await page.getByRole('link', { name: 'Live calls' }).click();
  await page.getByRole('heading', { name: 'Live calls', exact: true }).waitFor();
  if (expectedActive) await page.getByText(expectedActive.slice(0, 8), { exact: true }).waitFor();
  if (expectedActive && process.env.VOICE_ADMIN_SMOKE_END_ACTIVE === '1') {
    // Only the isolated smoke harness opts in to stopping its own temporary test room.
    const live = new URL(process.env.VOICE_ADMIN_VOICE_URL ?? 'http://127.0.0.1:8765');
    assert.equal(live.protocol, 'http:'); assert.ok(['127.0.0.1', 'localhost'].includes(live.hostname));
    const ended = await fetch(`${live.origin}/v1/tenants/commerce/voice/sessions/${expectedActive}`, {
      method: 'DELETE', headers: { Authorization: `Bearer ${customerToken}` },
    });
    assert.equal(ended.status, 200);
    await page.getByRole('heading', { name: 'Recently ended mobile calls' }).waitFor();
    const row = page.getByRole('row').filter({ hasText: expectedActive.slice(0, 8) });
    await row.locator('.pill').filter({ hasText: 'ended' }).waitFor();
    assert.ok(!(await state()).voice.active.some(call => call.session_id === expectedActive));
    console.log('Live call status refreshed automatically after disconnect.');
  }
  await page.getByRole('link', { name: 'Recordings' }).click();
  await page.getByRole('heading', { name: 'Call recordings' }).waitFor();
  const recording = expectedRecording ?? initial.recordings.items.find(item => item.playable)?.call_id;
  if (recording) {
    const row = page.getByRole('row').filter({ hasText: recording.slice(0, 8) });
    await row.getByRole('button', { name: 'Play' }).click();
    await page.getByLabel('Recording playback').waitFor();
    await page.waitForFunction(() => Number.isFinite(document.querySelector('audio')?.duration) && document.querySelector('audio').duration > 0);
    await page.getByRole('button', { name: 'Close', exact: true }).click();
    await page.getByLabel('Recording playback').waitFor({ state: 'detached' });
    console.log('Private recording playback decoded successfully.');
  }
  await page.getByRole('link', { name: 'Configuration' }).click();
  await page.getByRole('heading', { name: 'Business features' }).waitFor();
  const order = page.getByRole('checkbox', { name: /Order lookup/ });
  assert.equal(await order.isChecked(), initial.settings.orders_enabled);
  if (process.env.VOICE_ADMIN_SMOKE_WRITE === '1') {
    original = initial.settings.orders_enabled;
    await order.setChecked(!original);
    await page.getByRole('button', { name: 'Save business features' }).click();
    await page.getByText('Configuration saved.').waitFor();
    assert.equal((await state()).settings.orders_enabled, !original);
    await page.reload();
    await page.getByRole('heading', { name: 'Business features' }).waitFor();
    assert.equal(await page.getByRole('checkbox', { name: /Order lookup/ }).isChecked(), !original);
    await page.getByRole('checkbox', { name: /Order lookup/ }).setChecked(original);
    await page.getByRole('button', { name: 'Save business features' }).click();
    await page.getByText('Configuration saved.').waitFor();
    assert.equal((await state()).settings.orders_enabled, original);
    original = undefined;
    console.log('Tenant feature update persisted and restored.');
  }
  await page.getByRole('link', { name: 'Investigation' }).click();
  await page.getByLabel('Investigation question').fill('Check order VR-4812');
  // Chromium may discard a consumed SSE body before DevTools reads it. Tee the actual UI response
  // in-page so wire order and bearer exclusion use the same bytes as the rendered investigation.
  await page.evaluate(() => {
    const original = window.fetch;
    window.fetch = async (...args) => {
      const response = await original(...args);
      if (response.url.endsWith('/api/investigations')) {
        window.fetch = original;
        window.investigationWire = response.clone().text();
      }
      return response;
    };
  });
  const streamResponse = page.waitForResponse(response => response.url().endsWith('/api/investigations'));
  await page.getByRole('button', { name: 'Investigate', exact: true }).click();
  const stream = await streamResponse;
  assert.equal(stream.headers()['x-vercel-ai-ui-message-stream'], 'v1');
  await page.getByText(/Order VR-4812.*shipped/i).waitFor();
  assert.equal(await page.getByText('Read order', { exact: true }).count(), 2);
  const wire = await page.evaluate(() => window.investigationWire);
  assert.ok(wire.indexOf('"kind":"tool_started"') >= 0);
  assert.ok(wire.indexOf('"kind":"tool_started"') < wire.indexOf('"kind":"result"'));
  assert.ok(!wire.includes(adminToken));

  await page.getByRole('link', { name: 'Usage & spending' }).click();
  await page.getByRole('heading', { name: 'Recorded external spend' }).waitFor();
  assert.equal(await page.getByLabel('Provider credential').count(), 0);
  if (process.env.VOICE_PHASE6_SMOKE_WRITE === '1') {
    const testOnlyKey = 'fixture-only-provider-key';
    await page.getByRole('button', { name: 'Review request-only settings' }).click();
    await page.getByLabel('Provider credential').fill(testOnlyKey);
    const saveResponse = page.waitForResponse(response => response.url().endsWith('/api/spending') && response.request().method() === 'POST');
    await page.getByRole('button', { name: 'Save request-only setup' }).click();
    assert.ok(!(await (await saveResponse).text()).includes(testOnlyKey));
    await page.getByRole('button', { name: 'Validate local vault' }).click();
    await page.getByText('Local vault verified. No provider contacted.').waitFor();
    await page.getByLabel('Destination').fill('+15550101234');
    await page.getByRole('button', { name: 'Prepare quote' }).click();
    await page.getByRole('heading', { name: 'Confirm exact scope' }).waitFor();
    await page.getByText('PSTN call · +15550101234').waitFor();
    await page.getByRole('button', { name: 'Approve quote' }).click();
    await page.getByText('Approval recorded. External dispatch remains disabled.').waitFor();
    const spending = await (await page.request.get(base + '/api/spending')).json();
    assert.equal(spending.external_spend_usd, 0);
    assert.equal(spending.paid_dispatch_enabled, false);
    assert.equal(spending.quotes.approved, 1);
    assert.ok(!JSON.stringify(spending).includes(testOnlyKey));
    await page.getByRole('button', { name: 'Disable request-only setup' }).click();
    await page.getByText('Request-only configuration disabled and credential removed.').waitFor();
    assert.equal((await (await page.request.get(base + '/api/spending')).json()).byok, null);
  }

  await signOut();
  await signIn('fintech', token('fintech', 'admin'));
  await page.getByRole('heading', { name: 'Overview' }).waitFor();
  await page.getByRole('heading', { name: 'Active calls' }).waitFor();
  const other = await state(); assert.equal(other.settings.tenant_id, 'fintech');
  if (expectedActive) assert.ok(!other.voice.active.some(call => call.session_id === expectedActive));
  if (recording) assert.ok(!other.recordings.items.some(item => item.call_id === recording));
  const foreign = await page.request.post(base + '/api/investigations', {
    headers: { Origin: base }, data: { query: 'Check order VR-4812' },
  });
  assert.equal(foreign.status(), 200);
  assert.doesNotMatch(await foreign.text(), /shipped/);
  await signOut();
  console.log('Browser admin authentication, tenant isolation, live calls, recordings and configuration passed.');
} finally {
  if (original !== undefined) {
    // The optional write check restores even if a later UI assertion failed.
    const current = await state().catch(() => null);
    if (current?.settings.tenant_id === 'commerce') await page.request.put(base + '/api/settings', { headers: { Origin: base }, data: {
      business_enabled: current.settings.business_enabled, orders_enabled: original, refunds_enabled: current.settings.refunds_enabled,
    } });
  }
  await browser.close();
}
