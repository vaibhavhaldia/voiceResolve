"""CPU INT8 Faster-Whisper transcription using locally available models."""

import asyncio
from pathlib import Path
from threading import Lock

import numpy as np

from ..config import Settings
from ..contracts import Audio, Transcript, Turn


class WhisperSTT:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._model = None
        self._lock = Lock()

    async def transcribe(self, audio: Audio, turn: Turn) -> Transcript:
        if audio.channels != 1 or audio.sample_rate != self.settings.stt_sample_rate:
            raise ValueError("Whisper requires normalized 16 kHz mono PCM")
        if not 0 < audio.duration_seconds <= self.settings.max_call_seconds:
            raise ValueError("Audio duration is outside the permitted range")
        return await asyncio.to_thread(self._transcribe, audio)

    def _transcribe(self, audio: Audio) -> Transcript:
        from faster_whisper import WhisperModel
        from faster_whisper.utils import download_model

        samples = np.frombuffer(audio.pcm, dtype="<i2").astype(np.float32) / 32768
        with self._lock:
            if self._model is None:
                model_path = Path(self.settings.stt_model)
                if not model_path.is_dir():
                    model_path = Path(download_model(
                        self.settings.stt_model, local_files_only=True
                    ))
                if not (model_path / "tokenizer.json").is_file():
                    raise ValueError("Local Whisper model must include tokenizer.json")
                self._model = WhisperModel(
                    str(model_path),
                    device=self.settings.stt_device,
                    compute_type=self.settings.stt_compute_type,
                    local_files_only=True,
                )
            language = None if self.settings.language == "auto" else self.settings.language
            segments, info = self._model.transcribe(
                samples, language=language, task="transcribe", beam_size=5
            )
            text = " ".join(segment.text.strip() for segment in segments).strip()
        return Transcript(text, info.language, info.language_probability)
