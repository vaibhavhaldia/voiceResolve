"""RTP v2 packet framing and bounded local telephone media reconstruction."""

from dataclasses import dataclass
from secrets import randbits
import struct

from .codecs import Codec, PACKET_SAMPLES, decode_pcm


@dataclass(frozen=True)
class RTPPacket:
    payload_type: int
    sequence: int
    timestamp: int
    ssrc: int
    payload: bytes
    marker: bool = False

    def pack(self) -> bytes:
        if not (0 <= self.payload_type < 128 and 0 <= self.sequence < 65536
                and 0 <= self.timestamp < 2**32 and 0 <= self.ssrc < 2**32):
            raise ValueError("Invalid RTP fields")
        return struct.pack("!BBHII", 0x80, (0x80 if self.marker else 0) | self.payload_type,
                           self.sequence, self.timestamp, self.ssrc) + self.payload

    @classmethod
    def parse(cls, data: bytes):
        if not 12 <= len(data) <= 4096:
            raise ValueError("Invalid RTP datagram size")
        first, second, sequence, timestamp, ssrc = struct.unpack_from("!BBHII", data)
        if first >> 6 != 2:
            raise ValueError("Unsupported RTP version")
        offset = 12 + 4 * (first & 15)
        if offset > len(data):
            raise ValueError("Truncated RTP CSRC list")
        if first & 0x10:
            if offset + 4 > len(data):
                raise ValueError("Truncated RTP extension")
            words = struct.unpack_from("!H", data, offset + 2)[0]
            offset += 4 + 4 * words
            if offset > len(data):
                raise ValueError("Truncated RTP extension data")
        end = len(data)
        if first & 0x20:
            padding = data[-1]
            if padding == 0 or end - padding < offset:
                raise ValueError("Invalid RTP padding")
            end -= padding
        return cls(second & 127, sequence, timestamp, ssrc, data[offset:end], bool(second & 128))


class RTPSender:
    def __init__(self, codec: Codec, *, sequence=None, timestamp=None, ssrc=None):
        self.codec = codec
        self.sequence = randbits(16) if sequence is None else sequence
        self.timestamp = randbits(32) if timestamp is None else timestamp
        self.ssrc = randbits(32) if ssrc is None else ssrc
        self.sent = 0

    def packet(self, payload: bytes, *, marker=False) -> bytes:
        if len(payload) != PACKET_SAMPLES:
            raise ValueError("Expected one 20 ms G.711 payload")
        packet = RTPPacket(self.codec.payload_type, self.sequence, self.timestamp, self.ssrc, payload, marker)
        self.sequence = (self.sequence + 1) & 0xFFFF
        self.timestamp = (self.timestamp + PACKET_SAMPLES) & 0xFFFFFFFF
        self.sent += 1
        return packet.pack()


class RTPDiscontinuity(ValueError):
    """A timestamp or sequence discontinuity exceeds the supported media bound."""


class RTPReceiver:
    """Drop invalid/late packets and conceal bounded gaps with silence."""

    def __init__(self, codec: Codec, *, max_gap: int = 10):
        self.codec = codec
        self.max_gap = max_gap
        self.ssrc = None
        self.sequence = None
        self.timestamp = None
        self.received = 0
        self.invalid = 0
        self.late = 0
        self.missing = 0

    def accept(self, data: bytes) -> bytes:
        try:
            packet = RTPPacket.parse(data)
        except ValueError:
            self.invalid += 1
            return b""
        if (packet.payload_type != self.codec.payload_type or len(packet.payload) != PACKET_SAMPLES
                or (self.ssrc is not None and packet.ssrc != self.ssrc)):
            self.invalid += 1
            return b""
        gap = 0
        if self.sequence is not None:
            gap = (packet.sequence - self.sequence) & 0xFFFF
            if gap >= 0x8000:
                self.late += 1
                return b""
            if gap > self.max_gap or packet.timestamp != (self.timestamp + gap * PACKET_SAMPLES) & 0xFFFFFFFF:
                raise RTPDiscontinuity("RTP sequence or media timestamp discontinuity")
        self.ssrc = packet.ssrc
        self.sequence = (packet.sequence + 1) & 0xFFFF
        self.timestamp = (packet.timestamp + PACKET_SAMPLES) & 0xFFFFFFFF
        self.received += 1
        self.missing += gap
        return bytes(gap * PACKET_SAMPLES * 2) + decode_pcm(packet.payload, self.codec)

    def metrics(self):
        return {"received_packets": self.received, "invalid_packets": self.invalid,
                "late_packets": self.late, "concealed_packets": self.missing}
