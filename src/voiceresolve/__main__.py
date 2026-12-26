"""Configuration check and local audio/transcription development commands."""

import argparse
import asyncio
from dataclasses import asdict
import json
from pathlib import Path
import sys
from time import perf_counter

from .privacy import sanitized
from . import __version__
from .config import Settings
from .prompts import SYSTEM_PROMPT


def main() -> None:
    parser = argparse.ArgumentParser(description="VoiceResolve local development")
    commands = parser.add_subparsers(dest="command")
    capture = commands.add_parser("record")
    capture.add_argument("wav", type=Path)
    capture.add_argument("--seconds", type=float, default=5)
    for command in ("inspect", "play"):
        sub = commands.add_parser(command)
        sub.add_argument("wav", type=Path)
    transcribe = commands.add_parser("transcribe")
    transcribe.add_argument("wav", type=Path)
    transcribe.add_argument("--repeat", type=int, default=1)
    normalize_cmd = commands.add_parser("normalize")
    normalize_cmd.add_argument("wav", type=Path)
    normalize_cmd.add_argument("output", type=Path)
    vad = commands.add_parser("vad", help="Detect the first speech endpoint in a WAV")
    vad.add_argument("wav", type=Path)
    vad.add_argument("--output", type=Path, help="Write the detected utterance as PCM WAV")
    speak = commands.add_parser("synthesize")
    speak.add_argument("text")
    speak.add_argument("output", type=Path)
    generate = commands.add_parser("generate")
    generate.add_argument("prompt")
    generate.add_argument("--system", default=SYSTEM_PROMPT)
    chat = commands.add_parser("chat")
    chat.add_argument("prompts", nargs="+")
    chat.add_argument("--system", default=SYSTEM_PROMPT)
    voice = commands.add_parser("voice", help="Run local audio-to-audio turns")
    voice.add_argument("wavs", type=Path, nargs="*", help="Input WAVs; omit with --mic")
    voice.add_argument("--mic", action="store_true", help="Record from the default microphone")
    voice.add_argument("--seconds", type=float, default=5, help="Seconds per microphone turn")
    voice.add_argument("--turns", type=int, default=1, help="Number of microphone turns")
    voice.add_argument("--output-dir", type=Path, default=Path("voice-replies"))
    voice.add_argument("--play", action="store_true", help="Play each synthesized reply")
    voice.add_argument("--stream", action="store_true", help="Stream Ollama text and synthesize sentence chunks")
    voice.add_argument("--system", default=SYSTEM_PROMPT)
    for command in (chat, voice):
        command.add_argument("--business-tenant", help="Opt into the authenticated business workflow")
        command.add_argument("--business-principal", help="Principal from the local credential file")
        command.add_argument("--business-variant", choices=("single", "specialist"), default="single")
        command.add_argument("--business-credentials", type=Path, default=Path("output/business/demo-access.json"))
    generate.add_argument("--repeat", type=int, default=1)
    from .live.cli import add_commands
    add_commands(commands)
    args = parser.parse_args()
    if args.command in {"chat", "voice"} and bool(args.business_tenant) != bool(args.business_principal):
        parser.error("--business-tenant and --business-principal must be supplied together")
    if getattr(args, "repeat", 1) < 1:
        parser.error("--repeat must be positive")
    if args.command == "voice":
        if args.mic == bool(args.wavs):
            parser.error("voice requires WAV input or --mic")
        if args.turns < 1 or args.seconds <= 0:
            parser.error("--turns and --seconds must be positive")
    try:
        settings = Settings.from_env()
        if args.command is None:
            print(f"VoiceResolve {__version__}: local-only configuration validated")
            print(f"STT: {settings.stt_provider} ({settings.stt_device}/{settings.stt_compute_type})")
            print(f"LLM: {settings.llm_provider}")
            print(f"TTS: {settings.tts_provider}")
        else:
            run_command(args, settings)
    except KeyboardInterrupt:
        raise SystemExit("Interrupted") from None
    except Exception as error:
        raise SystemExit(f"{type(error).__name__}: {error}") from None


def conversation_provider(args, settings):
    from .contracts import Session
    from .providers.ollama import OllamaLLM

    if not getattr(args, "business_tenant", None):
        return Session(), OllamaLLM(settings)
    from .business.tools import BusinessTools, Credential
    from .business.workflow import BusinessAgent
    from .business.specialists import workflow_for

    credential = Credential.load(args.business_credentials, args.business_tenant, args.business_principal)
    toolkit = BusinessTools.from_credential(credential)
    return Session(tenant_id=credential.tenant_id), BusinessAgent(
        workflow_for(args.business_variant).from_settings(toolkit, settings))


def business_result(provider):
    result = getattr(provider, "last_result", None)
    return {"business": result} if result is not None else {}


def run_command(args: argparse.Namespace, settings: Settings) -> None:
    def emit(event):
        if args.command == "live-web":
            print(json.dumps({"service": "voice", "event": event.name, "elapsed_ms": event.elapsed_ms}), file=sys.stderr)
        else:
            print(json.dumps(sanitized(asdict(event))), file=sys.stderr)

    if args.command == "live-web":
        from .live.rooms import LiveSettings
        from .live.web import serve
        serve(settings, LiveSettings.from_env(), args.web_root, args.port, emit, args.system,
              mobile=args.mobile)
        return

    if args.command.startswith("live-"):
        from .live.cli import run_live_command
        asyncio.run(run_live_command(args, settings, emit))
        return

    if args.command == "voice":
        from .audio import play, read_wav, record, write_wav
        from .context import Conversation
        from .contracts import Event
        from .providers.platform import PlatformTTS
        from .providers.whisper import WhisperSTT

        async def voice_turns():
            stt = WhisperSTT(settings)
            session, llm = conversation_provider(args, settings)
            tts = PlatformTTS(settings)
            if args.business_tenant:
                from .business.provider_access import MeteredSTT, MeteredTTS
                gate = llm.workflow.toolkit.provider_gate
                stt, tts = MeteredSTT(gate, stt, settings), MeteredTTS(gate, tts, settings)
            conversation = Conversation(session, args.system, settings.max_context_turns)
            args.output_dir.mkdir(parents=True, exist_ok=True)

            async def receive_chunk(audio):
                return None

            for source in ([None] * args.turns if args.mic else args.wavs):
                if source is None:
                    print(f"Recording {args.seconds:g} seconds...", file=sys.stderr, flush=True)
                    audio = record(args.seconds, settings.stt_sample_rate,
                                   max_seconds=settings.max_call_seconds)
                else:
                    audio = read_wav(source, max_seconds=settings.max_call_seconds)
                result = await conversation.voice_reply(
                    audio, stt, llm, tts, emit, max_seconds=settings.max_call_seconds,
                    sample_rate=settings.stt_sample_rate,
                    on_audio=receive_chunk if args.stream else None,
                    sentence_max_chars=settings.llm_sentence_max_chars,
                    chunk_queue_size=settings.tts_chunk_queue_size,
                )
                output = args.output_dir / f"{result.turn.turn_id}.wav"
                write_wav(output, result.audio)
                print(json.dumps({
                    "turn": asdict(result.turn), "transcript": asdict(result.transcript),
                    "text": result.text, "output": str(output),
                    "duration_seconds": result.audio.duration_seconds,
                    **business_result(llm),
                }, ensure_ascii=False), flush=True)
                if args.play:
                    started = perf_counter()
                    emit(Event(result.turn, "playback.started"))
                    try:
                        play(result.audio)
                    except BaseException as error:
                        emit(Event(result.turn, "playback.failed", (perf_counter() - started) * 1000,
                                   type(error).__name__))
                        raise
                    emit(Event(result.turn, "playback.completed", (perf_counter() - started) * 1000))

        asyncio.run(voice_turns())
        return

    if args.command == "vad":
        from .audio import read_wav, write_wav
        from .live.vad import NoSpeechError, detect_endpoint

        audio = read_wav(args.wav, max_seconds=settings.max_call_seconds)
        try:
            endpoint = detect_endpoint(audio, settings)
        except NoSpeechError:
            print(json.dumps({"speech_detected": False}))
            return
        if args.output is not None:
            write_wav(args.output, endpoint.audio)
        print(json.dumps({
            "speech_detected": True, "speech_start_ms": endpoint.speech_start_ms,
            "speech_end_ms": endpoint.speech_end_ms, "endpoint_ms": endpoint.endpoint_ms,
            "reason": endpoint.reason, "duration_seconds": endpoint.audio.duration_seconds,
        }))
        return

    if args.command == "synthesize":
        from .audio import write_wav
        from .contracts import Session
        from .providers.platform import PlatformTTS
        from .runtime import synthesize_reply

        audio = asyncio.run(synthesize_reply(PlatformTTS(settings), args.text,
                                             Session().new_turn(), emit))
        write_wav(args.output, audio)
        print(json.dumps({"output": str(args.output), "duration_seconds": audio.duration_seconds}))
        return

    if args.command == "chat":
        from .context import Conversation
        async def chat_turns():
            session, provider = conversation_provider(args, settings)
            conversation = Conversation(session, args.system, settings.max_context_turns)
            for prompt in args.prompts:
                reply = await conversation.reply(provider, prompt, emit)
                print(json.dumps({"text": reply, **business_result(provider)}, ensure_ascii=False))

        asyncio.run(chat_turns())
        return

    if args.command == "generate":
        from .contracts import Message, Session
        from .providers.ollama import OllamaLLM
        from .runtime import generate_reply

        async def generate_repeatedly():
            provider = OllamaLLM(settings)
            session = Session()
            messages = (Message("system", args.system), Message("user", args.prompt))
            for _ in range(args.repeat):
                reply = await generate_reply(provider, messages, session.new_turn(), emit)
                print(json.dumps({"text": reply}, ensure_ascii=False))

        asyncio.run(generate_repeatedly())
        return
    from .audio import normalize, play, read_wav, record, write_wav

    if args.command == "record":
        print(f"Recording {args.seconds:g} seconds...", flush=True)
        audio = record(args.seconds, settings.stt_sample_rate,
                       max_seconds=settings.max_call_seconds)
        write_wav(args.wav, audio)
        print(f"Saved {args.wav}")
        return
    audio = read_wav(args.wav, max_seconds=settings.max_call_seconds)
    if args.command == "inspect":
        print(json.dumps({"sample_rate": audio.sample_rate, "channels": audio.channels,
                          "encoding": audio.encoding, "duration_seconds": audio.duration_seconds}))
    elif args.command == "play":
        play(audio)
    elif args.command == "normalize":
        write_wav(args.output, normalize(audio, settings.stt_sample_rate))
    elif args.command == "transcribe":
        from .contracts import Session
        from .providers.whisper import WhisperSTT
        from .runtime import transcribe_turn

        async def transcribe_repeatedly():
            provider = WhisperSTT(settings)
            session = Session()
            normalized = normalize(audio, settings.stt_sample_rate)
            for _ in range(args.repeat):
                result = await transcribe_turn(provider, normalized, session.new_turn(), emit)
                print(json.dumps(asdict(result), ensure_ascii=False))

        asyncio.run(transcribe_repeatedly())


if __name__ == "__main__":
    main()
