"""Configuration check and local audio/transcription development commands."""

import argparse
import asyncio
from dataclasses import asdict
import json
from pathlib import Path
import sys

from . import __version__
from .config import Settings


def main() -> None:
    parser = argparse.ArgumentParser(description="VoiceResolve local development")
    commands = parser.add_subparsers(dest="command")
    capture = commands.add_parser("record")
    capture.add_argument("wav", type=Path)
    capture.add_argument("--seconds", type=float, default=5)
    for command in ("inspect", "play", "transcribe"):
        sub = commands.add_parser(command)
        sub.add_argument("wav", type=Path)
    normalize_cmd = commands.add_parser("normalize")
    normalize_cmd.add_argument("wav", type=Path)
    normalize_cmd.add_argument("output", type=Path)
    args = parser.parse_args()
    try:
        settings = Settings.from_env()
        if args.command is None:
            print(f"VoiceResolve {__version__}: local-only configuration validated")
            print(f"STT: {settings.stt_provider} ({settings.stt_device}/{settings.stt_compute_type})")
            print(f"LLM: {settings.llm_provider}")
            print(f"TTS: {settings.tts_provider}")
        else:
            run_command(args, settings)
    except Exception as error:
        raise SystemExit(f"{type(error).__name__}: {error}") from None


def run_command(args: argparse.Namespace, settings: Settings) -> None:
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

        def emit(event):
            print(json.dumps(asdict(event)), file=sys.stderr)

        result = asyncio.run(transcribe_turn(
            WhisperSTT(settings), normalize(audio, settings.stt_sample_rate),
            Session().new_turn(), emit,
        ))
        print(json.dumps(asdict(result), ensure_ascii=False))


if __name__ == "__main__":
    main()
