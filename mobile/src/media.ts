import type { Room } from 'livekit-client';
import type { CallMedia } from './call.ts';

export function roomMedia(
  room: Pick<Room, 'connect' | 'disconnect' | 'localParticipant'>,
  audio: Pick<CallMedia, 'permission' | 'startAudio' | 'stopAudio'>,
): CallMedia {
  return {
    ...audio,
    async connect(session) {
      try { await room.connect(session.url, session.token, { autoSubscribe: true }); }
      catch { throw new Error('Could not join the local voice room.'); }
    },
    async microphone(enabled) {
      // The continuous Python receiver subscribes to this named microphone track.
      await room.localParticipant.setMicrophoneEnabled(enabled, undefined, {
        name: 'utterance-stream', dtx: false,
      });
      if (room.localParticipant.isMicrophoneEnabled !== enabled) throw new Error('Microphone is unavailable.');
    },
    async disconnect() { await room.disconnect(); },
  };
}

type ReplyTrack = { kind: string; setVolume(volume: number): void };
type ReplyPublication = { trackSid: string; trackName: string; setSubscribed(subscribed: boolean): void };

/** Stop the exact obsolete native reply track as soon as the trusted worker marks it interrupted. */
export class ReplyAudioGuard {
  private active?: { track: ReplyTrack; publication: ReplyPublication };
  private obsolete = new Set<string>();

  subscribed(identity: string, track: ReplyTrack, publication: ReplyPublication) {
    if (identity !== 'worker' || track.kind !== 'audio' || publication.trackName !== 'reply-stream') return;
    if (this.obsolete.has(publication.trackSid)) {
      this.silence(track, publication);
      return;
    }
    if (this.active && this.active.publication.trackSid !== publication.trackSid) {
      this.stop(this.active.publication.trackSid);
    }
    this.active = { track, publication };
  }

  private silence(track: ReplyTrack, publication: ReplyPublication) {
    try { track.setVolume(0); } catch { /* The native track may already be closed. */ }
    try { publication.setSubscribed(false); } catch { /* The publication may already be gone. */ }
  }

  private stop(sid: string) {
    this.obsolete.add(sid);
    if (this.obsolete.size > 256) this.obsolete.delete(this.obsolete.values().next().value!);
    if (this.active?.publication.trackSid === sid) {
      const { track, publication } = this.active;
      this.active = undefined;
      this.silence(track, publication);
    }
  }

  interrupted(payload: Uint8Array, identity?: string, kind?: number, topic?: string) {
    // LiveKit's reliable data packet kind is 0; only the room's authenticated worker can signal interruption.
    if (identity !== 'worker' || kind !== 0 || topic !== 'voiceresolve.reply.interrupted'
        || !payload.length || payload.length > 128) return;
    const sid = String.fromCharCode(...payload);
    if (/^[A-Za-z0-9_-]+$/.test(sid)) this.stop(sid);
  }

  unsubscribed(sid: string) {
    if (this.active?.publication.trackSid === sid) this.active = undefined;
  }

  clear() {
    if (this.active) this.stop(this.active.publication.trackSid);
  }
}
