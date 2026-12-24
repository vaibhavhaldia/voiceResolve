"""Developer commands for local rooms and a single streamed WebRTC voice turn."""

import asyncio
from dataclasses import asdict
import json
from pathlib import Path
import sys
import signal

from ..prompts import SYSTEM_PROMPT
from .rooms import LiveSettings, RoomScope


def add_commands(commands) -> None:
    browser = commands.add_parser("live-web", help="Start the local browser voice client and session gateway")
    browser.add_argument("--port", type=int, default=8765)
    browser.add_argument("--system", default=SYSTEM_PROMPT)
    browser.add_argument("--web-root", type=Path, default=Path("web"))
    browser.add_argument("--mobile", action="store_true", help="Enable authenticated native voice API")
    for name, help_text in (
        ("live-room", "Create a local two-participant room"),
        ("live-participants", "List participants in a scoped local room"),
        ("live-token", "Mint a short-lived room participant token"),
        ("live-worker", "Join a local room and detect one speech endpoint and process the turn"),
        ("live-probe", "Send a WAV over WebRTC and save the returned audio"),
    ):
        parser = commands.add_parser(name, help=help_text)
        parser.add_argument("--tenant", default="local-development")
        parser.add_argument("--session", required=True)
        if name == "live-token":
            parser.add_argument("--role", required=True, choices=("user", "worker"))
            parser.add_argument("--ttl", type=int, default=300)
        elif name == "live-worker":
            parser.add_argument("--system", default=SYSTEM_PROMPT)
        elif name == "live-probe":
            parser.add_argument("wav", type=Path)
            parser.add_argument("output", type=Path)
            parser.add_argument("--play", action="store_true")
            parser.add_argument("--interrupt", type=Path, help="Send another WAV during the first reply")
            parser.add_argument("--interrupt-after", type=float, default=0.25,
                                help="Seconds after receiving audible reply media to interrupt")


async def _with_shutdown(operation):
    """Let SIGTERM cancel the room task so its disconnect/cleanup runs."""
    loop = asyncio.get_running_loop()
    task = asyncio.current_task()
    terminated = False

    def terminate():
        nonlocal terminated
        terminated = True
        task.cancel()

    loop.add_signal_handler(signal.SIGTERM, terminate)
    try:
        return await operation
    except asyncio.CancelledError:
        if terminated:
            raise SystemExit(143) from None
        raise
    finally:
        loop.remove_signal_handler(signal.SIGTERM)


async def run_live_command(args, settings, emit) -> None:
    settings.validate_local_policy()
    live = LiveSettings.from_env()
    scope = RoomScope(args.tenant, args.session)
    try:
        from livekit import api
        from livekit import rtc
    except ImportError:
        raise RuntimeError("Install the LiveKit SDKs with python -m pip install -e '.[live]'") from None
    from .rooms import create_room, join_token, room_participants

    if args.command == "live-room":
        async with asyncio.timeout(settings.timeout_seconds):
            result = await create_room(live, scope)
        print(json.dumps(result), flush=True)
    elif args.command == "live-participants":
        async with asyncio.timeout(settings.timeout_seconds):
            identities = await room_participants(live, scope)
        print(json.dumps({"room": scope.name, "participants": identities}), flush=True)
    elif args.command == "live-token":
        print(join_token(live, scope, args.role, args.ttl), flush=True)
    elif args.command == "live-worker":
        from ..providers.ollama import OllamaLLM
        from ..providers.platform import PlatformTTS
        from ..providers.whisper import WhisperSTT
        from .worker import VoiceWorker
        from .transport import run_worker

        worker = VoiceWorker(settings, scope, WhisperSTT(settings), OllamaLLM(settings),
                             PlatformTTS(settings), emit, args.system)
        result = await _with_shutdown(run_worker(live, scope, worker, lambda: print(
            json.dumps({"room": scope.name, "participant": "worker", "state": "ready"}),
            file=sys.stderr, flush=True,
        )))
        print(json.dumps({"turn": asdict(result.turn), "transcript": asdict(result.transcript),
                          "text": result.text}, ensure_ascii=False), flush=True)
    elif args.command == "live-probe":
        from ..audio import play, read_wav, write_wav
        from .transport import run_probe

        audio = read_wav(args.wav, max_seconds=settings.max_call_seconds)
        interruption = read_wav(args.interrupt, max_seconds=settings.max_call_seconds) if args.interrupt else None
        result = await _with_shutdown(run_probe(live, scope, audio, settings.max_call_seconds,
                                 silence_ms=settings.vad_silence_ms,
                                 buffer_frames=settings.media_buffer_frames, interrupt=interruption,
                                 interrupt_after=args.interrupt_after))
        write_wav(args.output, result)
        print(json.dumps({"room": scope.name, "output": str(args.output),
                          "duration_seconds": result.duration_seconds}), flush=True)
        if args.play:
            play(result)
