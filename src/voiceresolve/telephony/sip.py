"""Strict SIP/SDP subset used by the loopback UDP interoperability harness."""

from dataclasses import dataclass
import re

from .codecs import Codec, PACKET_MS

HOST = "127.0.0.1"
MAX_MESSAGE = 16384
_URI = re.compile(r"sip:([0-9]{1,15})@(?:127\.0\.0\.1|localhost)(?::([0-9]{1,5}))?", re.I)
_TOKEN = re.compile(r"[A-Za-z0-9.!%*_+`'~-]{1,128}")
_CSEQ = re.compile(r"([0-9]{1,10}) ([A-Z]+)")


@dataclass(frozen=True)
class SIPMessage:
    start: str
    headers: dict[str, str]
    body: bytes = b""

    @classmethod
    def parse(cls, packet):
        if not 1 <= len(packet) <= MAX_MESSAGE:
            raise ValueError("Invalid SIP message size")
        head, separator, body = packet.partition(b"\r\n\r\n")
        if not separator:
            raise ValueError("Missing SIP header delimiter")
        lines = head.decode("ascii").split("\r\n")
        headers = {}
        for line in lines[1:]:
            name, colon, value = line.partition(":")
            name = name.lower()
            if (not colon or not re.fullmatch("[a-z0-9-]+", name) or name in headers
                    or any(ord(ch) < 32 or ord(ch) > 126 for ch in value)):
                raise ValueError("Unsupported or malformed SIP header")
            headers[name] = value.strip()
        length = headers.get("content-length")
        if length is None or not length.isdecimal() or len(length) > 6 or int(length) != len(body):
            raise ValueError("Invalid SIP content length")
        if not lines[0] or any(ord(ch) < 32 for ch in lines[0]):
            raise ValueError("Invalid SIP start line")
        return cls(lines[0], headers, body)

    @property
    def status(self):
        match = re.fullmatch(r"SIP/2\.0 ([1-6][0-9]{2}) .+", self.start)
        if not match:
            raise ValueError("Expected SIP response")
        return int(match[1])

    @property
    def method(self):
        match = re.fullmatch(r"([A-Z]+) (\S+) SIP/2\.0", self.start)
        if not match:
            raise ValueError("Expected SIP request")
        return match[1]

    @property
    def dialed(self):
        match = _URI.fullmatch(self.start.split()[1])
        if not match or (match[2] is not None and not 1 <= int(match[2]) <= 65535):
            raise ValueError("Only numeric loopback SIP destinations are supported")
        return match[1]

    @property
    def cseq(self):
        match = _CSEQ.fullmatch(self.headers.get("cseq", ""))
        if not match or not 1 <= int(match[1]) < 2**31:
            raise ValueError("Invalid SIP CSeq")
        return int(match[1]), match[2]

    @property
    def call_id(self):
        value = self.headers.get("call-id", "")
        if not re.fullmatch(r"[A-Za-z0-9.!%*_+@\-]{1,128}", value):
            raise ValueError("Invalid SIP Call-ID")
        return value

    def validate_request(self):
        method = self.method
        if self.cseq[1] != method or not self.call_id:
            raise ValueError("SIP method and CSeq disagree")
        via = self.headers.get("via", "")
        if not via.startswith("SIP/2.0/UDP ") or not re.search(r";branch=z9hG4bK[A-Za-z0-9-]+(?:;|$)", via):
            raise ValueError("Expected one UDP Via and transaction branch")
        if not header_tag(self.headers.get("from", "")) or not self.headers.get("to"):
            raise ValueError("Missing SIP dialog headers")
        return method


def header_tag(value):
    match = re.search(r"(?:^|;)\s*tag=([^;\s>]+)(?:;|$)", value)
    return match[1] if match and _TOKEN.fullmatch(match[1]) else None


def message(start, headers, body=b""):
    lines = [start, *(f"{key}: {value}" for key, value in headers.items()),
             f"Content-Length: {len(body)}", "", ""]
    return "\r\n".join(lines).encode("ascii") + body


_REASONS = {100: "Trying", 200: "OK", 400: "Bad Request", 404: "Not Found",
            405: "Method Not Allowed", 481: "Call/Transaction Does Not Exist",
            486: "Busy Here", 487: "Request Terminated", 488: "Not Acceptable Here",
            500: "Server Internal Error", 503: "Service Unavailable"}


def response(request, code, *, tag=None, body=b"", contact=None):
    headers = {name: request.headers[name] for name in ("via", "from", "to", "call-id", "cseq")}
    if tag and not header_tag(headers["to"]):
        headers["to"] += f";tag={tag}"
    if contact:
        headers["contact"] = f"<{contact}>"
    if code == 405:
        headers["allow"] = "INVITE, ACK, CANCEL, BYE, OPTIONS"
    if body:
        headers["content-type"] = "application/sdp"
    return message(f"SIP/2.0 {code} {_REASONS[code]}", headers, body)


@dataclass(frozen=True)
class MediaOffer:
    port: int
    codec: Codec


def parse_sdp(body: bytes, supported=(Codec.PCMU, Codec.PCMA)):
    lines = body.decode("ascii").splitlines()
    if not lines or lines[0] != "v=0":
        raise ValueError("Invalid SDP version")
    media = [line for line in lines if line.startswith("m=")]
    if len(media) != 1:
        raise ValueError("Expected one audio media description")
    parts = media[0].split()
    if len(parts) < 4 or parts[0] != "m=audio" or parts[2] != "RTP/AVP":
        raise ValueError("Expected RTP/AVP audio")
    if not parts[1].isdecimal() or not 1 <= int(parts[1]) <= 65535:
        raise ValueError("Invalid RTP port")
    connections = [line for line in lines if line.startswith("c=")]
    if not connections or len(connections) > 2 or any(line != f"c=IN IP4 {HOST}" for line in connections):
        raise ValueError("Only loopback RTP is permitted")
    if any(line in ("a=sendonly", "a=recvonly", "a=inactive") for line in lines):
        raise ValueError("Expected bidirectional SDP audio")
    if any(line != f"a=ptime:{PACKET_MS}" for line in lines if line.startswith("a=ptime:")):
        raise ValueError("Expected 20 ms RTP packet duration")
    maps = {}
    for line in lines:
        if line.startswith("a=rtpmap:"):
            match = re.fullmatch(r"a=rtpmap:([0-9]{1,3}) ([^\s]+)", line)
            if not match or int(match[1]) in maps:
                raise ValueError("Invalid RTP mapping")
            maps[int(match[1])] = match[2].casefold()
    if any(not value.isdecimal() or len(value) > 3 or not 0 <= int(value) <= 127 for value in parts[3:]):
        raise ValueError("Invalid RTP payload type")
    for value in parts[3:]:
        for codec in supported:
            if int(value) == codec.payload_type:
                if maps.get(int(value), codec.rtpmap.casefold()) in (codec.rtpmap.casefold(), codec.rtpmap.casefold() + "/1"):
                    return MediaOffer(int(parts[1]), codec)
    raise ValueError("No supported G.711 codec")


def sdp(port: int, codecs: tuple[Codec, ...]) -> bytes:
    if not 1 <= port <= 65535 or not codecs:
        raise ValueError("Invalid local media description")
    types = " ".join(str(codec.payload_type) for codec in codecs)
    lines = ["v=0", f"o=voiceresolve 0 0 IN IP4 {HOST}", "s=VoiceResolve local SIP",
             f"c=IN IP4 {HOST}", "t=0 0", f"m=audio {port} RTP/AVP {types}"]
    lines.extend(f"a=rtpmap:{codec.payload_type} {codec.rtpmap}" for codec in codecs)
    lines.extend((f"a=ptime:{PACKET_MS}", "a=sendrecv", ""))
    return "\r\n".join(lines).encode("ascii")
