/** Server-side adapter. Browser sessions contain an opaque identifier; Python credentials remain in this process. */
import { randomBytes } from 'node:crypto';
import type { AdminIdentity } from './types.ts';

const COOKIE = 'vr_admin_session';
const TTL = 8 * 60 * 60;
const TOKEN = /^[A-Za-z0-9_-]{43}$/;
const TENANT = /^[a-z0-9][a-z0-9-]{0,62}$/;
const CALL_ID = /^[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}$/i;
type Session = { identity: AdminIdentity; token: string; expires: number };
const shared = globalThis as typeof globalThis & { vrAdminSessions?: Map<string, Session> };
const sessions = shared.vrAdminSessions ??= new Map<string, Session>();

export class ApiError extends Error {
  readonly status: number;
  constructor(status: number, message: string) { super(message); this.status = status; }
}

export function guardRequest(request: Request, mutation = false) {
  const host = request.headers.get('host') ?? new URL(request.url).host;
  const match = /^(127\.0\.0\.1|localhost):([1-9][0-9]{0,4})$/.exec(host);
  if (!match || Number(match[2]) > 65535) throw new ApiError(403, 'Local dashboard access only.');
  if (mutation && request.headers.get('origin') !== `http://${host}`) {
    throw new ApiError(403, 'Cross-origin request rejected.');
  }
}

function cookieId(request: Request): string | undefined {
  const matches = (request.headers.get('cookie') ?? '').split(';').map(item => item.trim())
    .filter(item => item.startsWith(`${COOKIE}=`));
  if (matches.length !== 1) return undefined;
  const id = matches[0].slice(COOKIE.length + 1);
  return TOKEN.test(id) ? id : undefined;
}

function cookie(id: string, age: number) {
  return `${COOKIE}=${id}; Path=/; HttpOnly; SameSite=Strict; Max-Age=${age}`;
}

export function json(data: unknown, status = 200, headers?: HeadersInit): Response {
  const merged = new Headers(headers);
  merged.set('Cache-Control', 'private, no-store');
  return Response.json(data, { status, headers: merged });
}

export async function handle(operation: () => Promise<Response>): Promise<Response> {
  try { return await operation(); }
  catch (error) {
    if (error instanceof ApiError) return json({ error: error.message }, error.status);
    return json({ error: 'The dashboard service is unavailable.' }, 503);
  }
}

export async function body(request: Request) {
  if (request.headers.get('content-type')?.split(';')[0].trim() !== 'application/json') {
    throw new ApiError(415, 'Expected a JSON request.');
  }
  if (Number(request.headers.get('content-length')) > 4096) throw new ApiError(413, 'Request is too large.');
  const text = await request.text();
  if (text.length > 4096) throw new ApiError(413, 'Request is too large.');
  try {
    const value = JSON.parse(text);
    if (!value || typeof value !== 'object' || Array.isArray(value)) throw new Error();
    return value;
  } catch { throw new ApiError(400, 'Invalid request.'); }
}

export function localOrigin(service: 'business' | 'voice'): string {
  const value = service === 'business'
    ? process.env.VOICE_ADMIN_BUSINESS_URL ?? 'http://127.0.0.1:8000'
    : process.env.VOICE_ADMIN_VOICE_URL ?? 'http://127.0.0.1:8765';
  try {
    const url = new URL(value);
    if (url.protocol !== 'http:' || !['127.0.0.1', 'localhost'].includes(url.hostname)
        || !url.port || url.username || url.password || url.pathname !== '/' || url.search || url.hash) throw new Error();
    return url.origin;
  } catch { throw new ApiError(503, 'Configure a local backend origin.'); }
}

export async function backend(session: Pick<Session, 'token'> & { identity: Pick<AdminIdentity, 'tenant_id'> }, path: string,
                       options: { service?: 'business' | 'voice'; method?: 'GET' | 'PUT' | 'POST' | 'DELETE'; body?: object; signal?: AbortSignal } = {}): Promise<Response> {
  const service = options.service ?? 'business';
  const url = `${localOrigin(service)}/v1/tenants/${session.identity.tenant_id}${path}`;
  let response: Response;
  try {
    response = await fetch(url, { method: options.method ?? 'GET',
      headers: { Authorization: `Bearer ${session.token}`, ...(options.body ? { 'Content-Type': 'application/json' } : {}) },
      body: options.body ? JSON.stringify(options.body) : undefined, cache: 'no-store', redirect: 'error',
      signal: options.signal ?? AbortSignal.timeout(10000),
    });
  } catch { throw new ApiError(503, 'Could not reach the local backend.'); }
  if (!response.ok) {
    const messages: Record<number, string> = { 401: 'Your sign-in has expired.', 403: 'Tenant administrator access required.',
      404: 'The requested resource is unavailable.', 409: 'The request conflicts with current state.', 422: 'Check the configuration values.' };
    const status = messages[response.status] ? response.status : 503;
    throw new ApiError(status, messages[status] ?? 'The local backend is unavailable.');
  }
  return response;
}

async function read(session: Session, path: string, service?: 'business' | 'voice') {
  return (await backend(session, path, { service })).json();
}

export async function login(request: Request): Promise<Response> {
  guardRequest(request, true);
  const value = await body(request);
  const tenant = typeof value.tenant === 'string' ? value.tenant.trim() : '';
  const token = typeof value.token === 'string' ? value.token.trim() : '';
  if (typeof tenant !== 'string' || !TENANT.test(tenant) || typeof token !== 'string' || !TOKEN.test(token)) {
    throw new ApiError(422, 'Enter a valid tenant and 43-character access token.');
  }
  let identity;
  try { identity = await (await backend({ identity: { tenant_id: tenant }, token }, '/me')).json(); }
  catch (error) {
    if (error instanceof ApiError && error.status === 401) throw new ApiError(401, 'Invalid tenant or access token.');
    throw error;
  }
  if (identity.tenant_id !== tenant || identity.role !== 'tenant_admin' || typeof identity.principal_id !== 'string') {
    throw new ApiError(403, 'Tenant administrator access required.');
  }
  const admin: AdminIdentity = { tenant_id: identity.tenant_id, principal_id: identity.principal_id, role: 'tenant_admin' };
  const now = Date.now();
  for (const [key, entry] of sessions) if (entry.expires <= now) sessions.delete(key);
  const old = cookieId(request);
  if (old) sessions.delete(old);
  if (sessions.size >= 128) throw new ApiError(503, 'The dashboard session limit has been reached.');
  const id = randomBytes(32).toString('base64url');
  sessions.set(id, { identity: admin, token, expires: now + TTL * 1000 });
  return json(admin, 200, { 'Set-Cookie': cookie(id, TTL) });
}

export function logout(request: Request): Response {
  guardRequest(request, true);
  const id = cookieId(request);
  if (id) sessions.delete(id);
  return json({ signed_out: true }, 200, { 'Set-Cookie': cookie('', 0) });
}

export async function requireAdmin(request: Request, mutation = false): Promise<Session> {
  guardRequest(request, mutation);
  const id = cookieId(request);
  const session = id ? sessions.get(id) : undefined;
  if (!id || !session || session.expires <= Date.now()) {
    if (id) sessions.delete(id);
    throw new ApiError(401, 'Sign in to your tenant dashboard.');
  }
  try {
    const actor = await (await backend(session, '/me')).json();
    if (actor.tenant_id !== session.identity.tenant_id || actor.principal_id !== session.identity.principal_id || actor.role !== 'tenant_admin') {
      throw new ApiError(403, 'Tenant administrator access required.');
    }
  } catch (error) {
    if (error instanceof ApiError && (error.status === 401 || error.status === 403)) sessions.delete(id);
    throw error;
  }
  return session;
}

export async function identity(request: Request) {
  return json((await requireAdmin(request)).identity);
}

function pageOffset(request: Request, key: string): number {
  const value = new URL(request.url).searchParams.get(key) ?? '0';
  if (!/^\d{1,6}$/.test(value) || Number(value) > 100000) throw new ApiError(400, 'Invalid page offset.');
  return Number(value);
}

export async function dashboard(request: Request) {
  const session = await requireAdmin(request);
  const recent = pageOffset(request, 'recentOffset');
  const recordingsOffset = pageOffset(request, 'recordingsOffset');
  const [settings, operations, calls, recordings, voice] = await Promise.all([
    read(session, '/settings'), read(session, '/telephony/operation-policy'),
    read(session, `/admin/calls?limit=50&offset=${recent}`),
    read(session, `/admin/recordings?limit=50&offset=${recordingsOffset}`),
    read(session, '/admin/voice/live', 'voice').catch(error => {
      if (error instanceof ApiError && [401, 403].includes(error.status)) throw error;
      return null; // Voice gateway status is independent of the business API.
    }),
  ]);
  return json({ settings, operations, calls, recordings, voice });
}

export async function saveSettings(request: Request) {
  const session = await requireAdmin(request, true);
  const value = await body(request);
  return json(await (await backend(session, '/admin/settings', { method: 'PUT', body: value })).json());
}

export async function saveOperations(request: Request) {
  const session = await requireAdmin(request, true);
  const value = await body(request);
  return json(await (await backend(session, '/telephony/operation-policy', { method: 'POST', body: value })).json());
}

export async function recording(request: Request, callId: string) {
  const session = await requireAdmin(request);
  if (!CALL_ID.test(callId)) throw new ApiError(404, 'Recording unavailable.');
  const result = await backend(session, `/telephony/calls/${callId}/recording/audio`);
  if (!result.headers.get('content-type')?.startsWith('audio/wav')) throw new ApiError(503, 'Recording unavailable.');
  return new Response(result.body, { headers: { 'Content-Type': 'audio/wav', 'Cache-Control': 'private, no-store',
    'Content-Disposition': 'inline; filename=call.wav', 'X-Content-Type-Options': 'nosniff' } });
}
