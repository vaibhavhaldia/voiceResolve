import { VoiceApiError, type CallMode, type CallSnapshot, type Session } from './api.ts';

export type Phase = 'idle' | 'connecting' | 'connected' | 'reconnecting' | 'ending' | 'ended' | 'error';
export type CallState = { phase: Phase; muted: boolean; message: string; snapshot?: CallSnapshot; syncLost?: boolean };

export interface CallMedia {
  permission(): Promise<boolean>;
  startAudio(): Promise<void>;
  stopAudio(): Promise<void>;
  connect(session: Session): Promise<void>;
  microphone(enabled: boolean): Promise<void>;
  disconnect(): Promise<void>;
}

export interface CallApi {
  start(mode?: CallMode): Promise<Session>;
  status(id: string, signal?: AbortSignal): Promise<CallSnapshot>;
  stop(id: string): Promise<CallSnapshot | void>;
}

export class CallController {
  state: CallState = { phase: 'idle', muted: true, message: '' };
  private session?: Session;
  private audio = false;
  private connected = false;
  private closing = false;
  private operation?: Promise<void>;
  private ending?: Promise<void>;
  private pollTimer?: ReturnType<typeof setTimeout>;
  private reconnectTimer?: ReturnType<typeof setTimeout>;
  private pollAbort?: AbortController;
  private permissionGranted = false;
  private backgrounded = false;
  private lastStatusAt = 0;
  private api: CallApi;
  private media: CallMedia;
  private changed: (state: CallState) => void;
  private mode: CallMode;
  private pollMs: number;
  private reconnectMs: number;

  constructor(api: CallApi, media: CallMedia, changed: (state: CallState) => void,
              options: { mode?: CallMode; pollMs?: number; reconnectMs?: number } = {}) {
    this.api = api;
    this.media = media;
    this.changed = changed;
    this.mode = options.mode ?? 'conversation';
    this.pollMs = options.pollMs ?? 700;
    this.reconnectMs = options.reconnectMs ?? 20000;
  }

  private update(phase: Phase, muted: boolean, message = '') {
    this.state = { ...this.state, phase, muted, message };
    this.changed(this.state);
  }

  private showSnapshot(value: CallSnapshot) {
    if (value.sequence < (this.state.snapshot?.sequence ?? 0)) return;
    this.state = { ...this.state, snapshot: value, syncLost: false };
    this.changed(this.state);
  }

  start(): Promise<void> {
    if (this.state.phase !== 'idle') return Promise.resolve();
    this.update('connecting', true, 'Checking microphone permission…');
    this.operation = this.open();
    return this.operation;
  }

  private async open() {
    try {
      if (!await this.media.permission()) throw new Error('Microphone permission is required. Enable it in Settings and try again.');
      this.permissionGranted = true;
      if (this.closing) return;
      if (this.backgrounded) { void this.end('Call ended when the app moved to the background.'); return; }
      this.update('connecting', true, 'Preparing your voice session…');
      this.session = await this.api.start(this.mode);
      if (this.closing) return;
      this.audio = true;
      await this.media.startAudio();
      if (this.closing) return;
      this.connected = true;
      await this.media.connect(this.session);
      if (this.closing) return;
      await this.media.microphone(true);
      if (!this.closing) {
        this.update('connected', false);
        this.lastStatusAt = Date.now();
        this.schedulePoll();
      }
    } catch (error) {
      const released = await this.cleanup();
      if (!this.closing) {
        const message = error instanceof Error ? error.message : 'Unable to start the call.';
        this.update('error', true, released ? message : 'Call failed. Cleanup could not be confirmed.');
      }
    }
  }

  private schedulePoll() {
    if (!this.closing && !this.pollTimer) {
      this.pollTimer = setTimeout(() => { this.pollTimer = undefined; void this.refresh(); }, this.pollMs);
    }
  }

  async refresh(): Promise<void> {
    if (this.closing || this.pollAbort || !this.session) return;
    const id = this.session.session_id;
    const abort = new AbortController();
    this.pollAbort = abort;
    try {
      const value = await this.api.status(id, abort.signal);
      if (this.closing || this.session?.session_id !== id) return;
      this.lastStatusAt = Date.now();
      this.showSnapshot(value);
      if (value.state === 'ended' || value.state === 'error') void this.end(value.reason || 'Call ended.');
    } catch (error) {
      if (this.closing) return;
      if (error instanceof VoiceApiError && [401, 404].includes(error.status)) {
        void this.end('Voice session access ended.');
      } else if (Date.now() - this.lastStatusAt >= this.reconnectMs) {
        void this.end('The local voice service could not be reached.');
      } else {
        this.state = { ...this.state, syncLost: true };
        this.changed(this.state);
      }
    } finally {
      if (this.pollAbort === abort) this.pollAbort = undefined;
      this.schedulePoll();
    }
  }

  reconnecting(): void {
    if (this.closing || this.state.phase !== 'connected') return;
    this.update('reconnecting', this.state.muted, 'Reconnecting to the voice room…');
    this.reconnectTimer = setTimeout(() => { void this.end('The voice room could not reconnect.'); }, this.reconnectMs);
  }

  async reconnected(): Promise<void> {
    if (this.closing || this.state.phase !== 'reconnecting') return;
    const restore = async () => {
      if (this.closing || this.state.phase !== 'reconnecting') return;
      try {
        await this.media.microphone(!this.state.muted);
        if (!this.closing) {
          if (this.reconnectTimer !== undefined) clearTimeout(this.reconnectTimer);
          this.update('connected', this.state.muted);
          void this.refresh();
        }
      } catch {
        void this.end('Microphone could not be restored after reconnecting.');
      }
    };
    this.operation = (this.operation ?? Promise.resolve()).then(restore);
    await this.operation;
  }

  disconnected(): void {
    if (this.session && !this.closing) void this.end('The voice room disconnected.');
  }

  background(): void {
    // The permission dialog can temporarily leave the activity before provisioning.
    this.backgrounded = true;
    if ((this.session || this.permissionGranted) && !this.closing) void this.end('Call ended when the app moved to the background.');
  }

  foreground(): void { this.backgrounded = false; }

  async toggleMute(): Promise<void> {
    if (this.state.phase !== 'connected' || this.closing) return;
    const change = async () => {
      if (this.closing || this.state.phase !== 'connected') return;
      const muted = !this.state.muted;
      try {
        await this.media.microphone(!muted);
        if (!this.closing) this.update(this.state.phase, muted);
      } catch {
        if (!this.closing) this.update(this.state.phase, this.state.muted, 'Could not change the microphone.');
      }
    };
    this.operation = (this.operation ?? Promise.resolve()).then(change);
    await this.operation;
  }

  end(message = 'Call ended.'): Promise<void> {
    if (this.ending) return this.ending;
    if (this.state.phase === 'ended' || this.state.phase === 'error') return Promise.resolve();
    this.closing = true;
    if (this.pollTimer !== undefined) clearTimeout(this.pollTimer);
    if (this.reconnectTimer !== undefined) clearTimeout(this.reconnectTimer);
    this.pollAbort?.abort();
    this.update('ending', true, 'Ending call…');
    this.ending = (async () => {
      await this.operation;
      const released = await this.cleanup();
      this.update('ended', true, released ? message : 'Call ended. Cleanup could not be confirmed.');
    })();
    return this.ending;
  }

  private async cleanup(): Promise<boolean> {
    let released = true;
    if (this.connected) {
      this.connected = false;
      try { await this.media.disconnect(); } catch { released = false; }
    }
    if (this.audio) {
      this.audio = false;
      try { await this.media.stopAudio(); } catch { released = false; }
    }
    if (this.session) {
      const id = this.session.session_id;
      this.session = undefined;
      try {
        const final = await this.api.stop(id);
        if (final) this.showSnapshot(final);
      } catch { released = false; }
    }
    return released;
  }
}
