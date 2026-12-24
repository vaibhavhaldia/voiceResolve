import test from 'node:test';
import assert from 'node:assert/strict';
import { CallController } from '../src/call.ts';
import { VoiceApiError } from '../src/api.ts';
import { ReplyAudioGuard } from '../src/media.ts';

const session = { session_id: 'a'.repeat(32), room: 'room', url: 'ws://127.0.0.1:7880', token: 'session-token' };

const snapshot = (sequence = 1, state = 'active') => ({ session_id: session.session_id, state, sequence, turns: [], summary: {} });

function fixture({ allowed = true, connectFails = false, microFails = false, start, status, stop, reconnectMs, mode } = {}) {
  const steps = [];
  const states = [];
  const api = {
    start: async () => { steps.push('provision'); return start ? start() : session; },
    status: async (_id, signal) => status ? status(signal) : snapshot(),
    stop: async id => { assert.equal(id, session.session_id); steps.push('release'); return stop ? stop() : undefined; },
  };
  const media = {
    permission: async () => { steps.push('permission'); return allowed; },
    startAudio: async () => { steps.push('audio-start'); },
    stopAudio: async () => { steps.push('audio-stop'); },
    connect: async result => { assert.equal(result, session); steps.push('connect'); if (connectFails) throw Error('connect failed'); },
    disconnect: async () => { steps.push('disconnect'); },
    microphone: async enabled => { steps.push(`mic-${enabled}`); if (microFails) throw Error('mic failed'); },
  };
  return { controller: new CallController(api, media, state => states.push(state), { pollMs: 100000, reconnectMs, mode }), steps, states };
}

test('permission denial never provisions a room or starts audio', async () => {
  const { controller, steps } = fixture({ allowed: false });
  await controller.start();
  assert.equal(controller.state.phase, 'error');
  assert.match(controller.state.message, /permission/);
  assert.deepEqual(steps, ['permission']);
});

test('native call starts audio, publishes microphone, mutes and disconnects once', async () => {
  const { controller, steps } = fixture();
  await controller.start();
  assert.deepEqual(controller.state, { phase: 'connected', muted: false, message: '' });
  await controller.toggleMute();
  assert.equal(controller.state.muted, true);
  await controller.toggleMute();
  assert.equal(controller.state.muted, false);
  await Promise.all([controller.end(), controller.end()]);
  assert.equal(controller.state.phase, 'ended');
  assert.deepEqual(steps, ['permission', 'provision', 'audio-start', 'connect', 'mic-true', 'mic-false', 'mic-true', 'disconnect', 'audio-stop', 'release']);
});

for (const failure of ['connectFails', 'microFails']) {
  test(`${failure} tears down media and the provisioned server session`, async () => {
    const { controller, steps } = fixture({ [failure]: true });
    await controller.start();
    assert.equal(controller.state.phase, 'error');
    assert.deepEqual(steps.slice(-3), ['disconnect', 'audio-stop', 'release']);
  });
}

test('ending a pending call releases a late session without opening media', async () => {
  let resolve;
  const delayed = new Promise(done => { resolve = done; });
  const { controller, steps } = fixture({ start: () => delayed });
  const opening = controller.start();
  await Promise.resolve();
  const ending = controller.end();
  resolve(session);
  await Promise.all([opening, ending]);
  assert.deepEqual(steps, ['permission', 'provision', 'release']);
  assert.equal(controller.state.phase, 'ended');
});

test('LiveKit adapter subscribes to replies and publishes the persistent microphone contract', async () => {
  const { roomMedia } = await import('../src/media.ts');
  const observed = [];
  const participant = {
    isMicrophoneEnabled: false,
    async setMicrophoneEnabled(enabled, capture, publish) {
      this.isMicrophoneEnabled = enabled;
      observed.push({ enabled, capture, publish });
    },
  };
  const room = {
    localParticipant: participant,
    async connect(url, token, options) { observed.push({ url, token, options }); },
    async disconnect() { observed.push('disconnect'); },
  };
  const media = roomMedia(room, {
    permission: async () => true, startAudio: async () => {}, stopAudio: async () => {},
  });
  await media.connect(session);
  await media.microphone(true);
  await media.microphone(false);
  await media.disconnect();
  assert.deepEqual(observed, [
    { url: session.url, token: session.token, options: { autoSubscribe: true } },
    { enabled: true, capture: undefined, publish: { name: 'utterance-stream', dtx: false } },
    { enabled: false, capture: undefined, publish: { name: 'utterance-stream', dtx: false } },
    'disconnect',
  ]);
});


test('reconnect retains the same session and restores the mute choice', async () => {
  const { controller, steps } = fixture();
  await controller.start();
  await controller.toggleMute();
  controller.reconnecting();
  assert.equal(controller.state.phase, 'reconnecting');
  assert.equal(controller.state.muted, true);
  await controller.toggleMute();
  await controller.reconnected();
  assert.equal(controller.state.phase, 'connected');
  assert.equal(controller.state.muted, true);
  assert.equal(steps.filter(s => s === 'provision').length, 1);
  assert.equal(steps.filter(s => s === 'mic-false').length, 2);
  await controller.end();
  assert.equal(steps.filter(s => s === 'release').length, 1);
});

test('ending during reconnect ignores late reconnection and releases once', async () => {
  const { controller, steps } = fixture();
  await controller.start();
  controller.reconnecting();
  await controller.end();
  await controller.reconnected();
  controller.disconnected();
  assert.equal(controller.state.phase, 'ended');
  assert.equal(steps.filter(s => s === 'release').length, 1);
  assert.equal(steps.filter(s => s === 'mic-true').length, 1);
});

test('reconnect deadline stops the old session', async () => {
  const { controller, steps } = fixture({ reconnectMs: 15 });
  await controller.start();
  controller.reconnecting();
  await new Promise(resolve => setTimeout(resolve, 35));
  assert.equal(controller.state.phase, 'ended');
  assert.equal(steps.filter(s => s === 'release').length, 1);
});

test('Android background releases an active call and a late provisioned room', async () => {
  const first = fixture();
  await first.controller.start();
  first.controller.background();
  await first.controller.end();
  assert.equal(first.controller.state.phase, 'ended');
  assert.equal(first.steps.filter(s => s === 'release').length, 1);
  let resolve;
  const second = fixture({ start: () => new Promise(done => { resolve = done; }) });
  const opening = second.controller.start();
  await Promise.resolve();
  second.controller.background();
  resolve(session);
  await opening;
  await second.controller.end();
  assert.deepEqual(second.steps, ['permission', 'provision', 'release']);
});

test('polling ignores stale state, retries transient failures and shows the final snapshot', async () => {
  const results = [snapshot(9), new Error('network lost'), snapshot(2), snapshot(10)];
  const { controller } = fixture({ status: async () => { const result = results.shift(); if (result instanceof Error) throw result; return result; }, stop: () => snapshot(11, 'ended') });
  await controller.start();
  await controller.refresh();
  assert.equal(controller.state.snapshot.sequence, 9);
  await controller.refresh();
  assert.equal(controller.state.syncLost, true);
  await controller.refresh();
  assert.equal(controller.state.snapshot.sequence, 9);
  await controller.refresh();
  assert.equal(controller.state.snapshot.sequence, 10);
  assert.equal(controller.state.syncLost, false);
  await controller.end();
  assert.equal(controller.state.snapshot.sequence, 11);
});

test('access revocation and expired rooms terminate the call', async () => {
  const { controller, steps } = fixture({ status: async () => { throw new VoiceApiError('expired', 404); } });
  await controller.start();
  await controller.refresh();
  await controller.end();
  assert.equal(controller.state.phase, 'ended');
  assert.equal(steps.filter(s => s === 'release').length, 1);
});

test('only the exact obsolete worker reply is silenced, even if packets arrive before tracks', () => {
  const guard = new ReplyAudioGuard();
  const events = [];
  const reply = sid => [{ kind: 'audio', setVolume: v => events.push([sid, 'volume', v]) },
    { trackSid: sid, trackName: 'reply-stream', setSubscribed: v => events.push([sid, 'subscribe', v]) }];
  const marker = sid => Buffer.from(sid, 'ascii');
  guard.subscribed('worker', ...reply('old'));
  guard.interrupted(marker('old'), 'user', 0, 'voiceresolve.reply.interrupted');
  guard.interrupted(marker('old'), 'worker', 1, 'voiceresolve.reply.interrupted');
  assert.deepEqual(events, []);
  guard.interrupted(marker('old'), 'worker', 0, 'voiceresolve.reply.interrupted');
  guard.subscribed('worker', ...reply('new'));
  guard.interrupted(marker('old'), 'worker', 0, 'voiceresolve.reply.interrupted');
  guard.unsubscribed('old');
  assert.deepEqual(events, [['old', 'volume', 0], ['old', 'subscribe', false]]);
  guard.interrupted(marker('late'), 'worker', 0, 'voiceresolve.reply.interrupted');
  guard.subscribed('worker', ...reply('late'));
  assert.deepEqual(events.slice(-2), [['late', 'volume', 0], ['late', 'subscribe', false]]);
  guard.clear();
  assert.deepEqual(events.slice(-2), [['new', 'volume', 0], ['new', 'subscribe', false]]);
});
