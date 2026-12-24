export type Identity = {
  tenant_id: string;
  principal_id: string;
  role: string;
  customer_id: string | null;
};

export type CallMode = 'conversation' | 'business';
export type Session = { session_id: string; room: string; url: string; token: string };
export type BusinessOutcome = { status: string; intent: string | null; reference: string | null; record_status: string | null };
export type CallTurn = {
  turn_id: string; text: string; language: string | null; final: boolean; reply: string;
  status: 'pending' | 'completed' | 'interrupted' | 'failed' | 'incomplete';
  business?: BusinessOutcome;
};
export type ResolutionSummary = {
  outcome: 'no_conversation' | 'needs_follow_up' | 'verified_answer' | 'answered';
  completed_turns: number; interrupted_turns: number; failed_turns: number; incomplete_turns: number;
  last_request: string; last_reply: string; business: BusinessOutcome | null;
};
export type CallSnapshot = {
  session_id: string; mode: CallMode; state: 'connecting' | 'active' | 'ended' | 'error';
  reason: string | null; sequence: number; started_at: string; ended_at: string | null;
  activity: 'listening' | 'thinking' | 'speaking' | 'ended'; turns: CallTurn[];
  summary: ResolutionSummary; history_saved: boolean | null;
};
export type CallHistoryItem = Omit<CallSnapshot, 'turns'>;

export class VoiceApiError extends Error {
  readonly status: number;
  constructor(message: string, status: number) { super(message); this.status = status; }
}

export function mediaUrl(url: string): string {
  if (typeof url !== 'string') throw new Error('The voice server must use a local LiveKit address.');
  const match = /^ws:\/\/(?:127\.0\.0\.1|localhost|\[::1\]):([0-9]{1,5})$/.exec(url);
  if (!match || Number(match[1]) < 1 || Number(match[1]) > 65535) {
    throw new Error('The voice server must use a local LiveKit address.');
  }
  return url;
}

function sessionId(id: string): string {
  if (!/^[a-f0-9]{32}$/.test(id)) throw new Error('Invalid session ID.');
  return id;
}

function snapshot(result: any, id: string): CallSnapshot {
  if (!result || result.session_id !== id || !['connecting', 'active', 'ended', 'error'].includes(result.state)
      || !Array.isArray(result.turns) || !Number.isInteger(result.sequence) || !result.summary) {
    throw new Error('Invalid call details received.');
  }
  return result;
}

export class VoiceApi {
  private root: string;
  private token: string;
  private tenant: string;

  constructor(tenant: string, token: string, port = 8765) {
    if (!/^[a-z0-9][a-z0-9-]{0,62}$/.test(tenant)) throw new Error('Enter a valid tenant.');
    if (!/^[A-Za-z0-9_-]{43}$/.test(token)) throw new Error('Paste the 43-character access token.');
    if (!Number.isInteger(port) || port < 1 || port > 65535) throw new Error('Invalid server port.');
    this.tenant = tenant;
    this.root = `http://127.0.0.1:${port}/v1/tenants/${tenant}`;
    this.token = token;
  }

  private async request(path: string, method = 'GET', body?: object, signal?: AbortSignal, timeoutMs = 45000) {
    const controller = new AbortController();
    const abort = () => controller.abort();
    if (signal?.aborted) abort();
    signal?.addEventListener('abort', abort, { once: true });
    const timeout = setTimeout(abort, timeoutMs);
    try {
      const response = await fetch(this.root + path, {
        method,
        headers: { Authorization: `Bearer ${this.token}`, Accept: 'application/json',
          ...(method === 'POST' ? { 'Content-Type': 'application/json' } : {}) },
        body: method === 'POST' ? JSON.stringify(body ?? {}) : undefined,
        signal: controller.signal,
      });
      if (response.status === 401) throw new VoiceApiError('Access denied. Check your tenant and token.', 401);
      if (response.status === 404) throw new VoiceApiError('The voice session is unavailable.', 404);
      if (response.status === 503) throw new VoiceApiError('The local voice service is unavailable or busy.', 503);
      if (!response.ok) throw new VoiceApiError('The local voice service rejected the request.', response.status);
      return await response.json();
    } catch (error) {
      if (error instanceof TypeError || (error instanceof Error && error.name === 'AbortError')) {
        throw new Error('Could not reach the local voice service.');
      }
      throw error;
    } finally {
      signal?.removeEventListener('abort', abort);
      clearTimeout(timeout);
    }
  }

  async identity(): Promise<Identity> {
    const result = await this.request('/me');
    if (!result || result.tenant_id !== this.tenant || typeof result.principal_id !== 'string'
        || typeof result.role !== 'string') throw new Error('Invalid identity response.');
    return result;
  }

  async start(mode: CallMode = 'conversation'): Promise<Session> {
    const result = await this.request('/voice/sessions', 'POST', { mode });
    if (!result || typeof result.session_id !== 'string' || !/^[a-f0-9]{32}$/.test(result.session_id)) {
      throw new Error('Invalid session response.');
    }
    try {
      if (result.mode !== mode) throw new Error('Restart the updated local voice gateway to enable call modes.');
      if (typeof result.token !== 'string' || !result.token || typeof result.room !== 'string') {
        throw new Error('Invalid session credentials.');
      }
      return { session_id: result.session_id, room: result.room, token: result.token, url: mediaUrl(result.url) };
    } catch (error) {
      await this.stop(result.session_id).catch(() => {});
      throw error;
    }
  }

  async status(id: string, signal?: AbortSignal): Promise<CallSnapshot> {
    return snapshot(await this.request(`/voice/sessions/${sessionId(id)}`, 'GET', undefined, signal, 7000), id);
  }

  async stop(id: string): Promise<CallSnapshot> {
    return snapshot(await this.request(`/voice/sessions/${sessionId(id)}`, 'DELETE', undefined, undefined, 15000), id);
  }

  async history(offset = 0): Promise<CallHistoryItem[]> {
    const result = await this.request(`/voice/sessions?limit=50&offset=${offset}`, 'GET', undefined, undefined, 10000);
    if (!Array.isArray(result?.items)) throw new Error('Invalid call history received.');
    return result.items;
  }
}
