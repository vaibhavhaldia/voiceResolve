"""Local issued-token WebRTC acceptance probe for the native voice gateway."""

import argparse
import asyncio
import json
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from livekit import rtc

from voiceresolve.audio import read_wav, write_wav, normalize
from voiceresolve.business.tools import Credential
from voiceresolve.config import Settings
from voiceresolve.contracts import Audio
from voiceresolve.live.media import FRAME_SAMPLES, SAMPLE_RATE, audio_frames
from voiceresolve.live.transport import AudioReceiver


async def exchange(session, audio, settings, interrupt=None):
    # Only connect to the same local LiveKit addresses accepted by the gateway.
    url = urlsplit(session["url"])
    if (url.scheme != "ws" or url.hostname not in {"127.0.0.1", "localhost", "::1"}
            or not url.port or url.username or url.password or url.path or url.query or url.fragment):
        raise ValueError("Expected a local LiveKit origin")
    room = rtc.Room()
    receiver = AudioReceiver(room, "worker", "reply", settings.max_call_seconds, allow_stream=True)
    source = rtc.AudioSource(SAMPLE_RATE, 1, queue_size_ms=200)
    pending = []
    receivers = [receiver]
    async def send(clip):
        clip = normalize(clip, SAMPLE_RATE)
        silence = bytes(2 * (SAMPLE_RATE * (settings.vad_silence_ms + 1000) // 1000))
        for pcm in audio_frames(Audio(clip.pcm + silence, SAMPLE_RATE), pad=True):
            await source.capture_frame(rtc.AudioFrame(pcm, SAMPLE_RATE, 1, FRAME_SAMPLES))
        await source.wait_for_playout()

    async def capture(item):
        reply = await item.receive()
        await item.wait_for_end()
        return reply
    try:
        async with asyncio.timeout(settings.max_call_seconds):
            await room.connect(session["url"], session["token"])
            track = rtc.LocalAudioTrack.create_audio_track("utterance-stream", source)
            publication = await room.local_participant.publish_track(
                track, rtc.TrackPublishOptions(source=rtc.TrackSource.SOURCE_MICROPHONE, dtx=False))
            await publication.wait_for_subscription()
            first = asyncio.create_task(capture(receiver))
            pending.append(first)
            await send(audio)
            chosen = receiver
            if interrupt is not None:
                await receiver.first_audio.wait()
                replacement = AudioReceiver(room, "worker", "reply", settings.max_call_seconds, allow_stream=True)
                receivers.append(replacement)
                second = asyncio.create_task(capture(replacement))
                pending.append(second)
                await send(interrupt)
                await first
                if not receiver.interrupted:
                    raise RuntimeError("Expected the first voice response to be interrupted")
                chosen = replacement
                reply = await second
            else:
                reply = await first
            if chosen.interrupted or reply.duration_seconds <= 0:
                raise RuntimeError("Expected a completed voice response")
            return reply
    finally:
        for task in pending:
            if not task.done():
                task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
        try:
            for item in receivers:
                await item.close()
            await source.aclose()
        finally:
            await room.disconnect()


async def main(args):
    settings = Settings.from_env()
    settings.validate_local_policy()
    credential = Credential.load(args.credentials, args.tenant, args.principal)
    audio = read_wav(args.wav, max_seconds=settings.vad_max_utterance_seconds)
    interrupt = read_wav(args.interrupt, max_seconds=settings.vad_max_utterance_seconds) if args.interrupt else None
    headers = {"Authorization": f"Bearer {credential.token}"}
    root = f"http://127.0.0.1:{args.port}/v1/tenants/{credential.tenant_id}"
    async with httpx.AsyncClient(base_url=root, headers=headers, timeout=settings.timeout_seconds + 15,
                                 trust_env=False) as client:
        identity = (await client.get("/me")).raise_for_status().json()
        if (identity["tenant_id"], identity["principal_id"]) != (args.tenant, args.principal):
            raise RuntimeError("Unexpected authenticated identity")
        session = (await client.post("/voice/sessions", json={"mode": args.mode})).raise_for_status().json()
        route = f"/voice/sessions/{session['session_id']}"
        try:
            if session.get("mode") != args.mode:
                raise RuntimeError("Restart the updated local voice gateway to enable call modes")
            reply = await exchange(session, audio, settings, interrupt)
        finally:
            ended = (await client.delete(route)).raise_for_status().json()
        if ended["state"] != "ended":
            raise RuntimeError("Voice session did not end")
        archived = (await client.get(route)).raise_for_status().json()
        if not archived["history_saved"] or archived["summary"]["completed_turns"] < 1:
            raise RuntimeError("Expected a saved call with a completed response")
        if interrupt and archived["summary"]["interrupted_turns"] < 1:
            raise RuntimeError("Expected an interrupted turn in the saved history")
        history = (await client.get("/voice/sessions")).raise_for_status().json()["items"]
        if not any(item["session_id"] == session["session_id"] for item in history):
            raise RuntimeError("Completed call missing from history")
        if args.output:
            write_wav(args.output, reply)
        print(json.dumps({"tenant_id": identity["tenant_id"], "principal_id": identity["principal_id"],
                          "session_id": session["session_id"], "reply_audio_seconds": reply.duration_seconds,
                          "state": ended["state"], "history_saved": archived["history_saved"],
                          "summary": archived["summary"]}, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tenant", default="commerce")
    parser.add_argument("--principal", default="customer-1")
    parser.add_argument("--credentials", type=Path, default=Path("output/business/demo-access.json"))
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--wav", type=Path, default=Path("datasets/voice-en/1.0.0/audio/refund-status.wav"))
    parser.add_argument("--mode", choices=("conversation", "business"), default="conversation")
    parser.add_argument("--interrupt", type=Path, help="Second WAV injected after the first reply begins")
    parser.add_argument("--output", type=Path)
    asyncio.run(main(parser.parse_args()))
