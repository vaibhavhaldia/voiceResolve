"""Exercise gateway saturation, shared admission and real or controlled voice turns."""

import argparse
import asyncio
from dataclasses import replace
import json
from pathlib import Path
from time import perf_counter

from voiceresolve.config import Settings
from voiceresolve.live.media import FrameBuffer, MediaOverflowError


def pressure(capacity):
    buffer = FrameBuffer(capacity)
    for _ in range(capacity):
        buffer.put(b"\x00\x00")
    try:
        buffer.put(b"\x00\x00")
    except MediaOverflowError:
        return {"buffer_peak": buffer.high_watermark, "overflow_rejected": True}
    raise RuntimeError("An overfull audio buffer accepted a frame")


async def local(settings, count):
    from aiohttp import web
    from voiceresolve.live.rooms import LiveSettings
    from voiceresolve.live.web import BrowserSessions

    release = asyncio.Event()
    rooms = set()
    peak = 0

    async def create(live, scope):
        nonlocal peak
        rooms.add(scope.name)
        peak = max(peak, len(rooms))
        await asyncio.sleep(0)

    async def delete(live, scope):
        rooms.remove(scope.name)

    async def run(live, scope, worker, ready, **options):
        ready()
        await release.wait()

    manager = BrowserSessions(settings, LiveSettings("ws://127.0.0.1:7880", "test", "fixture" * 7),
                              lambda event: None, room_creator=create, room_deleter=delete, worker_runner=run)
    try:
        results = await asyncio.gather(*(manager.start(tenant_id=f"fixture-{i}") for i in range(count + 1)),
                                       return_exceptions=True)
        calls = [s for s in results if not isinstance(s, BaseException)]
        if (peak != count or len(calls) != count or manager.active_count != count or
                sum(isinstance(s, web.HTTPServiceUnavailable) for s in results) != 1):
            raise RuntimeError("Unexpected capacity result")
        deadline = manager.begin_drain()
        try:
            await manager.start()
        except web.HTTPServiceUnavailable as error:
            if error.headers.get("Retry-After") != "5":
                raise
        else:
            raise RuntimeError("Draining gateway accepted a new room")
        release.set()
        await deadline
        if rooms or manager.active_count or any(s.state != "ended" for s in calls):
            raise RuntimeError("Unreleased sessions")
        return {"mode": "controlled", "peak_rooms": peak, "completed": len(calls),
                "rejections": manager.refusals, "active_after_drain": manager.active_count}
    finally:
        await manager.close()


async def network(args, settings):
    import httpx
    from mobile_voice_smoke import exchange
    from voiceresolve.audio import read_wav
    from voiceresolve.business.tools import Credential

    credential = Credential.load(args.credentials, args.tenant, args.principal)
    clip = read_wav(args.wav, max_seconds=settings.vad_max_utterance_seconds)
    root = f"http://127.0.0.1:{args.port}/v1/tenants/{credential.tenant_id}"
    headers = {"Authorization": "Bearer " + credential.token}
    path = "/voice/sessions"
    calls = []

    async with httpx.AsyncClient(base_url=root, headers=headers, timeout=settings.timeout_seconds + 15,
                                 trust_env=False) as client:
        async def start():
            result = await client.post(path, json={"mode": "business"})
            if result.status_code == 201:
                calls.append(result.json())
            elif result.status_code != 503 or "Retry-After" not in result.headers:
                raise RuntimeError(f"Unexpected admission response {result.status_code}")
            return result.status_code

        async def talk(call):
            started = perf_counter()
            reply = await exchange(call, clip, settings)
            if reply.duration_seconds <= 0:
                raise RuntimeError("Gateway returned empty audio")
            return round((perf_counter() - started) * 1000)

        async def stop(call):
            url = path + "/" + call["session_id"]
            (await client.delete(url)).raise_for_status()
            return (await client.get(url)).raise_for_status().json()

        try:
            results = await asyncio.gather(*(start() for _ in range(args.sessions + 1)), return_exceptions=True)
            if len(calls) != args.sessions or results.count(503) != 1:
                raise RuntimeError(f"Expected {args.sessions} accepted and one capacity rejection. Check gateway limits.")
            if len({call["room"] for call in calls}) != len(calls):
                raise RuntimeError("Duplicate room")
            elapsed = await asyncio.gather(*(talk(call) for call in calls), return_exceptions=True)
        finally:
            saved = await asyncio.gather(*(stop(call) for call in calls), return_exceptions=True)
        completed = sum(isinstance(item, dict) and item["history_saved"] and item["state"] == "ended"
                        and item["summary"]["completed_turns"] > 0 for item in saved)
        durations = sorted(value for value in elapsed if isinstance(value, int))
        if completed != args.sessions or len(durations) != args.sessions:
            raise RuntimeError(f"Only {completed}/{args.sessions} sessions completed and saved. Check the gateway logs.")
        return {"mode": "webrtc", "peak_rooms": len(calls), "completed": completed,
                "rejections": {"capacity": 1}, "exchange_ms": durations}


async def main(args):
    settings = Settings.from_env()
    settings.validate_local_policy()
    report = await (network(args, settings) if args.live else local(
        replace(settings, max_concurrent_sessions=args.sessions, live_drain_seconds=2), args.sessions))
    print(json.dumps({**report, **pressure(settings.media_buffer_frames)}, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sessions", type=int, default=5, choices=range(1, 11))
    parser.add_argument("--live", action="store_true", help="Use the running local mobile gateway and demo account")
    parser.add_argument("--port", type=int, default=8765, choices=range(1, 65536), metavar="PORT")
    parser.add_argument("--credentials", type=Path, default=Path("output/business/demo-access.json"))
    parser.add_argument("--tenant", default="commerce")
    parser.add_argument("--principal", default="customer-1")
    parser.add_argument("--wav", type=Path, default=Path("datasets/voice-en/1.0.0/audio/order-reference.wav"))
    asyncio.run(main(parser.parse_args()))
