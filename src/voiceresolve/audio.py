"""PCM WAV input/output, microphone capture and playback."""

from pathlib import Path
import wave
from math import gcd

import numpy as np
from scipy.signal import resample_poly

from .contracts import Audio


def read_wav(path: Path, *, max_seconds: float = 180) -> Audio:
    try:
        with wave.open(str(path), "rb") as source:
            if source.getsampwidth() != 2 or source.getcomptype() != "NONE":
                raise ValueError("Expected uncompressed 16-bit PCM WAV")
            rate = source.getframerate()
            frames = source.getnframes()
            channels = source.getnchannels()
            if not 0 < frames / rate <= max_seconds:
                raise ValueError("WAV duration is outside the permitted range")
            pcm = source.readframes(frames)
            if len(pcm) != frames * channels * 2:
                raise ValueError("WAV data is truncated")
            return Audio(pcm, rate, channels)
    except (wave.Error, EOFError) as error:
        raise ValueError("Invalid PCM WAV file") from error


def write_wav(path: Path, audio: Audio) -> None:
    with wave.open(str(path), "wb") as destination:
        destination.setnchannels(audio.channels)
        destination.setsampwidth(2)
        destination.setframerate(audio.sample_rate)
        destination.writeframes(audio.pcm)


def normalize(audio: Audio, sample_rate: int = 16000) -> Audio:
    if sample_rate <= 0 or not audio.pcm:
        raise ValueError("Expected nonempty audio and positive target sample rate")
    if audio.channels == 1 and audio.sample_rate == sample_rate:
        return audio
    samples = np.frombuffer(audio.pcm, dtype="<i2").reshape(-1, audio.channels)
    mono = samples.astype(np.float32).mean(axis=1)
    if audio.sample_rate != sample_rate:
        divisor = gcd(audio.sample_rate, sample_rate)
        mono = resample_poly(mono, sample_rate // divisor, audio.sample_rate // divisor)
    pcm = np.clip(np.rint(mono), -32768, 32767).astype("<i2").tobytes()
    return Audio(pcm, sample_rate)


def record(seconds: float, sample_rate: int = 16000, *, max_seconds: float = 180) -> Audio:
    import sounddevice as sd

    if not 0 < seconds <= max_seconds or sample_rate <= 0:
        raise ValueError("Recording duration or sample rate is outside the permitted range")
    samples = sd.rec(int(round(seconds * sample_rate)), samplerate=sample_rate,
                     channels=1, dtype="int16", blocking=True)
    return Audio(samples.astype("<i2").tobytes(), sample_rate)


def play(audio: Audio) -> None:
    import sounddevice as sd

    samples = np.frombuffer(audio.pcm, dtype="<i2").reshape(-1, audio.channels)
    sd.play(samples, samplerate=audio.sample_rate, blocking=True)
