"""G.711 telephone PCM codecs and fixed-duration packet audio."""

from enum import Enum
import struct

from ..audio import normalize
from ..contracts import Audio

CLOCK_RATE = 8000
PACKET_MS = 20
PACKET_SAMPLES = CLOCK_RATE * PACKET_MS // 1000


class Codec(Enum):
    PCMU = 0
    PCMA = 8

    @property
    def payload_type(self):
        return self.value

    @property
    def rtpmap(self):
        return f"{self.name}/{CLOCK_RATE}"


def _encode_mulaw(sample: int) -> int:
    sign = 0x80 if sample < 0 else 0
    biased = min(abs(sample), 32635) + 0x84
    exponent = biased.bit_length() - 8
    mantissa = (biased >> (exponent + 3)) & 0x0F
    return (~(sign | (exponent << 4) | mantissa)) & 0xFF


def _decode_mulaw(value: int) -> int:
    value = (~value) & 0xFF
    magnitude = (((value & 0x0F) << 3) + 0x84) << ((value >> 4) & 7)
    magnitude -= 0x84
    return -magnitude if value & 0x80 else magnitude


def _encode_alaw(sample: int) -> int:
    mask = 0x55 if sample < 0 else 0xD5
    magnitude = -sample - 1 if sample < 0 else sample
    segment = max(0, magnitude.bit_length() - 8)
    shift = 4 if segment == 0 else segment + 3
    return ((segment << 4) | ((magnitude >> shift) & 0x0F)) ^ mask


def _decode_alaw(value: int) -> int:
    value ^= 0x55
    segment = (value >> 4) & 7
    magnitude = (value & 0x0F) << 4
    if segment == 0:
        magnitude += 8
    else:
        magnitude = (magnitude + 0x108) << (segment - 1)
    return magnitude if value & 0x80 else -magnitude


def encode_pcm(pcm: bytes, codec: Codec) -> bytes:
    if not isinstance(codec, Codec):
        raise ValueError("Unsupported G.711 codec")
    if len(pcm) % 2:
        raise ValueError("Incomplete PCM16 sample")
    encoder = _encode_mulaw if codec is Codec.PCMU else _encode_alaw
    return bytes(encoder(sample) for (sample,) in struct.iter_unpack("<h", pcm))


def decode_pcm(payload: bytes, codec: Codec) -> bytes:
    if not isinstance(codec, Codec):
        raise ValueError("Unsupported G.711 codec")
    decoder = _decode_mulaw if codec is Codec.PCMU else _decode_alaw
    return struct.pack(f"<{len(payload)}h", *(decoder(value) for value in payload))


def packet_audio(audio: Audio, codec: Codec):
    """Convert one complete clip to 8 kHz mono and yield padded 20 ms G.711 frames."""
    pcm = normalize(audio, CLOCK_RATE).pcm
    frame_bytes = PACKET_SAMPLES * 2
    for start in range(0, len(pcm), frame_bytes):
        frame = pcm[start:start + frame_bytes]
        yield encode_pcm(frame.ljust(frame_bytes, b"\0"), codec)


class TelephoneResampler:
    """Stateful 8-to-16 kHz linear interpolation for live narrowband PCM."""

    def __init__(self):
        self.previous: int | None = None

    def push(self, pcm: bytes) -> bytes:
        samples = []
        for (sample,) in struct.iter_unpack("<h", pcm):
            previous = sample if self.previous is None else self.previous
            samples.extend(((previous + sample) // 2, sample))
            self.previous = sample
        return struct.pack(f"<{len(samples)}h", *samples)
