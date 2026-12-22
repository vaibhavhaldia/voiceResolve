"""Controlled local SIP caller for real UDP signaling and paced G.711 RTP."""

import asyncio
from dataclasses import dataclass
from math import ceil
from uuid import uuid4

from ..contracts import Audio
from .codecs import CLOCK_RATE, PACKET_MS, PACKET_SAMPLES, Codec, encode_pcm, packet_audio
from .rtp import RTPReceiver, RTPSender
from .sip import HOST, SIPMessage, header_tag, message, parse_sdp, sdp


class SIPRejected(RuntimeError):
    def __init__(self, status):
        super().__init__(f"Local SIP request rejected ({status})")
        self.status = status


class DatagramInbox(asyncio.DatagramProtocol):
    def __init__(self, capacity=100):
        self.queue = asyncio.Queue(capacity)
        self.overflow = False

    def datagram_received(self, data, peer):
        try:
            self.queue.put_nowait((data, peer))
        except asyncio.QueueFull:
            self.overflow = True

    async def get(self, timeout):
        if self.overflow:
            raise RuntimeError("Local probe receive buffer overflow")
        item = await asyncio.wait_for(self.queue.get(), timeout)
        if self.overflow:
            raise RuntimeError("Local probe receive buffer overflow")
        return item


@dataclass(frozen=True)
class ProbeResult:
    audio: Audio
    codec: Codec
    signaling: list[int]
    sent_packets: int
    received_packets: int
    concealed_packets: int


class SIPProbe:
    def __init__(self, settings, dialed, port, codec):
        settings.validate_local_policy()
        if not 1 <= port <= 65535 or not dialed.isascii() or not dialed.isdecimal() or len(dialed) > 15:
            raise ValueError("Expected numeric local SIP destination and valid UDP port")
        self.settings = settings
        self.dialed = dialed
        self.peer = (HOST, port)
        self.uri = f"sip:{dialed}@{HOST}:{port}"
        self.codec = codec
        self.call_id = uuid4().hex
        self.from_tag = uuid4().hex
        self.to = f"<{self.uri}>"
        self.signaling = []
        self.sip_transport = None
        self.rtp_transport = None

    def request(self, method, cseq, *, body=b"", branch=None):
        port = self.sip_transport.get_extra_info("sockname")[1]
        headers = {"Via": f"SIP/2.0/UDP {HOST}:{port};branch=z9hG4bK{branch or uuid4().hex}",
                   "From": f"<sip:local-probe@{HOST}>;tag={self.from_tag}", "To": self.to,
                   "Call-ID": self.call_id, "CSeq": f"{cseq} {method}",
                   "Contact": f"<sip:local-probe@{HOST}:{port}>", "Max-Forwards": "70"}
        if body:
            headers["Content-Type"] = "application/sdp"
        return message(f"{method} {self.uri} SIP/2.0", headers, body)

    async def transaction(self, request, cseq, method):
        loop = asyncio.get_running_loop()
        end = loop.time() + min(10, self.settings.timeout_seconds)
        while loop.time() < end:
            self.sip_transport.sendto(request, self.peer)
            retry_at = min(end, loop.time() + .5)
            while loop.time() < retry_at:
                try:
                    data, peer = await self.sip_inbox.get(retry_at - loop.time())
                except TimeoutError:
                    break
                if peer != self.peer:
                    continue
                try:
                    reply = SIPMessage.parse(data)
                    code = reply.status
                    if reply.call_id != self.call_id or reply.cseq != (cseq, method):
                        continue
                except (ValueError, UnicodeError):
                    continue
                self.signaling.append(code)
                if code >= 200:
                    return reply
        raise TimeoutError("Local SIP transaction timed out")

    async def _receive(self, remote_media, receiver):
        pcm = bytearray()
        deadline = asyncio.get_running_loop().time() + self.settings.max_call_seconds
        while True:
            remaining = deadline - asyncio.get_running_loop().time()
            if remaining <= 0:
                raise TimeoutError("Local SIP response timed out")
            try:
                packet, peer = await self.rtp_inbox.get(min(remaining, .4 if pcm else remaining))
            except TimeoutError:
                if pcm:
                    break
                raise TimeoutError("No reply RTP received") from None
            if peer == remote_media:
                pcm.extend(receiver.accept(packet))
                if len(pcm) > 2 * CLOCK_RATE * self.settings.max_call_seconds:
                    raise ValueError("Reply RTP exceeds call duration")
        return Audio(bytes(pcm), CLOCK_RATE)

    async def run(self, audio: Audio, *, on_answered=None):
        if not 0 < audio.duration_seconds <= min(self.settings.vad_max_utterance_seconds,
                                                  self.settings.max_call_seconds):
            raise ValueError("Probe audio exceeds utterance duration")
        loop = asyncio.get_running_loop()
        self.sip_inbox = DatagramInbox()
        self.rtp_inbox = DatagramInbox(self.settings.media_buffer_frames)
        established = False
        receive_task = None
        try:
            self.sip_transport, _ = await loop.create_datagram_endpoint(
                lambda: self.sip_inbox, local_addr=(HOST, 0))
            self.rtp_transport, _ = await loop.create_datagram_endpoint(
                lambda: self.rtp_inbox, local_addr=(HOST, 0))
            port = self.rtp_transport.get_extra_info("sockname")[1]
            invite = self.request("INVITE", 1, body=sdp(port, (self.codec,)))
            answer = await self.transaction(invite, 1, "INVITE")
            if answer.status != 200:
                raise SIPRejected(answer.status)
            if not header_tag(answer.headers.get("to", "")) or answer.headers.get("content-type") != "application/sdp":
                raise ValueError("Missing SIP dialog tag or media answer")
            self.to = answer.headers["to"]
            offer = parse_sdp(answer.body, supported=(self.codec,))
            remote_media = (HOST, offer.port)
            self.sip_transport.sendto(self.request("ACK", 1), self.peer)
            established = True
            if on_answered is not None:
                await on_answered()
            # Let the loopback UAS process signaling before beginning media.
            await asyncio.sleep(.03)
            sender, receiver = RTPSender(self.codec), RTPReceiver(self.codec)
            receive_task = asyncio.create_task(self._receive(remote_media, receiver))
            for index, payload in enumerate(packet_audio(audio, self.codec)):
                self.rtp_transport.sendto(sender.packet(payload, marker=index == 0), remote_media)
                await asyncio.sleep(PACKET_MS / 1000)
            silence = encode_pcm(bytes(PACKET_SAMPLES * 2), self.codec)
            for _ in range(ceil((self.settings.vad_silence_ms + 320) / PACKET_MS)):
                self.rtp_transport.sendto(sender.packet(silence), remote_media)
                await asyncio.sleep(PACKET_MS / 1000)
            result = await receive_task
            bye = await self.transaction(self.request("BYE", 2), 2, "BYE")
            if bye.status != 200:
                raise SIPRejected(bye.status)
            established = False
            return ProbeResult(result, self.codec, self.signaling, sender.sent,
                               receiver.received, receiver.missing)
        finally:
            if receive_task:
                if not receive_task.done():
                    receive_task.cancel()
                await asyncio.gather(receive_task, return_exceptions=True)
            if established and self.sip_transport:
                self.sip_transport.sendto(self.request("BYE", 2), self.peer)
                await asyncio.sleep(.02)
            if self.rtp_transport:
                self.rtp_transport.close()
            if self.sip_transport:
                self.sip_transport.close()
