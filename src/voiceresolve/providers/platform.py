"""Local macOS speech synthesis using installed platform voices."""

import asyncio
from pathlib import Path
import tempfile

from ..audio import read_wav
from ..config import Settings
from ..contracts import Audio, Turn


class TTSError(RuntimeError):
    """Local speech synthesis failed."""


def select_voice(settings: Settings, text: str) -> str:
    language = settings.language
    if language == "auto":
        language = "hi" if any("\u0900" <= char <= "\u097f" for char in text) else "en"
    return settings.tts_hindi_voice if language == "hi" else settings.tts_voice


class PlatformTTS:
    def __init__(self, settings: Settings) -> None:
        settings.validate_local_policy()
        self.settings = settings

    async def synthesize(self, text: str, turn: Turn) -> Audio:
        if not text.strip():
            raise ValueError("Speech text must not be empty")
        voice = select_voice(self.settings, text)
        try:
            async with asyncio.timeout(self.settings.timeout_seconds):
                with tempfile.TemporaryDirectory(prefix="voiceresolve-tts-") as directory:
                    source = Path(directory) / "speech.txt"
                    aiff = Path(directory) / "speech.aiff"
                    wav = Path(directory) / "speech.wav"
                    source.write_text(text, encoding="utf-8")
                    await self._run("/usr/bin/say", "-v", voice, "-o", str(aiff), "-f", str(source))
                    await self._run("/usr/bin/afconvert", "-f", "WAVE", "-d", "LEI16@16000",
                                    "-c", "1", str(aiff), str(wav))
                    return read_wav(wav, max_seconds=self.settings.max_call_seconds)
        except TimeoutError:
            raise TTSError("Platform speech synthesis timed out") from None
        except (OSError, ValueError):
            raise TTSError("Platform speech synthesis could not produce PCM WAV") from None

    async def _run(self, *command: str) -> None:
        process = await asyncio.create_subprocess_exec(
            *command, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
        )
        try:
            status = await process.wait()
        except BaseException:
            if process.returncode is None:
                try:
                    process.kill()
                except ProcessLookupError:
                    pass
                await process.wait()
            raise
        if status:
            raise TTSError(f"Platform command failed: {Path(command[0]).name} (exit {status})")
