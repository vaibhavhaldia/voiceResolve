"""Local inbound SIP dispatch into the existing VoiceWorker and VAD pipeline."""

import asyncio
from collections import OrderedDict
from dataclasses import dataclass
import json
from pathlib import Path
import re
from time import monotonic
from uuid import uuid4

from ..config import Settings
from ..contracts import Event
from ..live.lifecycle import SessionLimitError, session_slot
from ..live.media import FrameBuffer, FRAME_SAMPLES
from ..live.rooms import RoomScope
from ..live.vad import SpeechEndpoint
from .codecs import PACKET_MS, TelephoneResampler, packet_audio, decode_pcm
from .handoff import HandoffResponder
from .rtp import RTPDiscontinuity, RTPReceiver, RTPSender
from .sip import HOST, SIPMessage, header_tag, parse_sdp, response, sdp


@dataclass(frozen=True)
class InboundRoutes:
    routes: dict[str, str]

    def __post_init__(self):
        if (not 1 <= len(self.routes) <= 100 or any(
            not isinstance(dial, str) or not re.fullmatch(r"[0-9]{1,15}", dial)
            or not isinstance(tenant, str) or not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,63}", tenant)
            for dial, tenant in self.routes.items()
        )):
            raise ValueError("Invalid local inbound route mapping")
        object.__setattr__(self, "routes", dict(self.routes))

    @classmethod
    def load(cls, path: Path):
        def unique(pairs):
            result = {}
            for key, value in pairs:
                if key in result:
                    raise ValueError("Duplicate inbound route configuration")
                result[key] = value
            return result
        raw = json.loads(path.read_text(), object_pairs_hook=unique)
        if (not isinstance(raw, dict) or set(raw) != {"schema_version", "routes"}
                or type(raw["schema_version"]) is not int or raw["schema_version"] != 1
                or not isinstance(raw["routes"], dict)):
            raise ValueError("Invalid inbound route configuration")
        return cls(raw["routes"])

    def resolve(self, dialed):
        return self.routes.get(dialed)


class _MediaProtocol(asyncio.DatagramProtocol):
    def __init__(self, dialog):
        self.dialog = dialog

    def datagram_received(self, data, peer):
        self.dialog.receive_media(data, peer)


class InboundDialog:
    def __init__(self, gateway, invite, raw, peer, tenant, offer, slot):
        self.gateway = gateway
        self.invite = invite
        self.invite_raw = raw
        self.peer = peer
        self.scope = RoomScope(tenant, uuid4().hex)
        self.tag = uuid4().hex
        self.codec = offer.codec
        self.remote_rtp = (HOST, offer.port)
        self.slot = slot
        self.state = "pending"
        self.invite_reply = response(invite, 100)
        self.ack = asyncio.Event()
        self.buffer = FrameBuffer(gateway.settings.media_buffer_frames)
        self.receiving = True
        self.receiver = RTPReceiver(self.codec)
        self.sender = RTPSender(self.codec)
        self.resampler = TelephoneResampler()
        self.media = None
        self.task = None
        self.started = False
        self.cleaned = False
        self.end_reason = None
        self.bye = None
        self.cancel = None
        self.completed_turns = 0
        self.foreign_packets = 0

    def emit(self, name, **extra):
        self.gateway.emit({"schema_version": 1, "event": name, "tenant_id": self.scope.tenant_id,
                           "session_id": self.scope.session_id, "codec": self.codec.name, **extra})

    def receive_media(self, data, peer):
        if peer != self.remote_rtp:
            self.foreign_packets += 1
            return
        if self.state != "active":
            return
        try:
            pcm = self.receiver.accept(data)
            if self.gateway.recorder is not None and pcm:
                self.gateway.recorder.capture(0,pcm)
            if self.receiving and pcm:
                normalized = self.resampler.push(pcm)
                frame_bytes = FRAME_SAMPLES * 2
                for offset in range(0, len(normalized), frame_bytes):
                    self.buffer.put(normalized[offset:offset + frame_bytes])
        except (RTPDiscontinuity, RuntimeError, ValueError):
            self.end("media_failed")

    def matches(self, request):
        return (header_tag(request.headers["from"]) == header_tag(self.invite.headers["from"])
                and header_tag(request.headers["to"]) == self.tag
                and request.dialed == self.invite.dialed)

    def acknowledge(self):
        if self.state == "awaiting_ack":
            self.state = "active"
            self.ack.set()
            if self.gateway.recorder is not None:
                self.gateway.recorder.start()
            self.emit("call.active", identity_verified=False)

    def end(self, reason):
        if self.end_reason is None:
            self.end_reason = reason
            self.state = "closing"
            if self.task and not self.task.done():
                self.task.cancel()

    async def _listen(self, worker):
        settings = self.gateway.settings
        turn = worker.conversation.session.new_turn()
        detector = SpeechEndpoint(settings)
        while True:
            frame = await asyncio.wait_for(self.buffer.get(), settings.live_idle_timeout_seconds)
            if frame is None:
                raise RuntimeError("RTP receive buffer closed")
            endpoint = detector.push(frame)
            if endpoint is not None:
                break
        self.receiving = False
        self.buffer.close()
        worker.emit(Event(turn, "vad.speech_started", audio_offset_ms=endpoint.speech_start_ms))
        worker.emit(Event(turn, "vad.speech_ended", audio_offset_ms=endpoint.speech_end_ms,
                          reason=endpoint.reason))
        worker.emit(Event(turn, "vad.endpoint", audio_offset_ms=endpoint.endpoint_ms,
                          reason=endpoint.reason, elapsed_ms=endpoint.endpoint_ms - endpoint.speech_end_ms))
        result = await worker.handle(endpoint.audio, turn=turn)
        for index, payload in enumerate(packet_audio(result.audio, self.codec)):
            self.media.sendto(self.sender.packet(payload, marker=index == 0), self.remote_rtp)
            if self.gateway.recorder is not None:
                self.gateway.recorder.capture(1,decode_pcm(payload,self.codec))
            await asyncio.sleep(PACKET_MS / 1000)
        self.completed_turns += 1
        self.emit("call.turn_completed", turn_id=result.turn.turn_id,
                  reply_audio_ms=result.audio.duration_seconds * 1000)
        self.buffer = FrameBuffer(settings.media_buffer_frames)
        self.resampler = TelephoneResampler()
        self.receiving = True

    async def run(self):
        self.started = True
        reason = "completed"
        try:
            async with asyncio.timeout(self.gateway.settings.max_call_seconds):
                self.media, _ = await asyncio.get_running_loop().create_datagram_endpoint(
                    lambda: _MediaProtocol(self), local_addr=(HOST, 0))
                port = self.media.get_extra_info("sockname")[1]
                self.state = "awaiting_ack"
                self.invite_reply = response(
                    self.invite, 200, tag=self.tag, body=sdp(port, (self.codec,)),
                    contact=f"sip:{self.invite.dialed}@{HOST}:{self.gateway.port}",
                )
                self.gateway.send(self.invite_reply, self.peer)
                self.emit("call.answered")
                await asyncio.wait_for(self.ack.wait(), self.gateway.settings.live_idle_timeout_seconds)
                worker = self.gateway.worker_factory(self.scope)
                worker.llm = HandoffResponder(worker.llm,self.gateway.handoff_queue)
                while self.completed_turns < self.gateway.settings.live_max_utterances:
                    await self._listen(worker)
                    if worker.llm.handoff_requested:
                        self.emit("call.handoff_fallback")
                        break
                self.receiving = False
                await asyncio.Future()  # Retain the established dialog until BYE or the call deadline.
        except asyncio.CancelledError:
            reason = self.end_reason or "shutdown"
        except TimeoutError:
            reason = "ack_timeout" if self.state == "awaiting_ack" else "call_timeout"
        except Exception as error:
            reason = "media_or_provider_failed"
            self.emit("call.failed", error_type=type(error).__name__)
            if self.state == "pending":
                self.invite_reply = response(self.invite, 503, tag=self.tag)
                self.gateway.send(self.invite_reply, self.peer)
        finally:
            self.cleanup(reason)

    def cleanup(self, reason):
        if self.cleaned:
            return
        self.cleaned = True
        self.state = "closed"
        self.buffer.close()
        if self.media:
            self.media.close()
        self.slot.__exit__(None, None, None)
        self.gateway.finished(self)
        self.emit("call.ended", reason=reason, completed_turns=self.completed_turns,
                  sent_packets=self.sender.sent, foreign_packets=self.foreign_packets,
                  **self.receiver.metrics())

    def task_finished(self, task):
        # A CANCEL or server shutdown can cancel the task before its coroutine starts.
        if not self.started:
            self.cleanup(self.end_reason or "shutdown")


class SIPGateway(asyncio.DatagramProtocol):
    """UDP loopback-only SIP UAS with per-call media, dispatch and admission."""

    def __init__(self, settings: Settings, routes: InboundRoutes, worker_factory, emit=lambda _: None,
                 *, expected_call_id=None, expected_destination=None, handoff_queue=None, recorder=None):
        settings.validate_local_policy()
        self.settings = settings
        self.routes = routes
        self.worker_factory = worker_factory
        if ((handoff_queue is not None or recorder is not None)
                and (expected_call_id is None or expected_destination is None)):
            raise ValueError("Call services require an authorized call ID and destination")
        self.expected_call_id=expected_call_id
        self.expected_destination=expected_destination
        self.handoff_queue=handoff_queue
        self.recorder=recorder
        self.emit = emit
        self.transport = None
        self.dialogs = {}
        self.closed = OrderedDict()
        self.shutting_down = False

    @property
    def port(self):
        return self.transport.get_extra_info("sockname")[1]

    async def start(self, port=0):
        if self.transport is not None:
            raise RuntimeError("SIP gateway has already been started")
        if not 0 <= port <= 65535:
            raise ValueError("Invalid local SIP port")
        self.transport, _ = await asyncio.get_running_loop().create_datagram_endpoint(
            lambda: self, local_addr=(HOST, port))
        return self

    def send(self, packet, peer):
        if self.transport and not self.transport.is_closing():
            self.transport.sendto(packet, peer)

    def finished(self, dialog):
        key = (dialog.peer, dialog.invite.call_id)
        self.dialogs.pop(key, None)
        self.closed[key] = (monotonic(), dialog.bye, dialog.cancel, dialog.invite_raw,
                            dialog.invite_reply if SIPMessage.parse(dialog.invite_reply).status >= 400 else None)
        while len(self.closed) > 128:
            self.closed.popitem(last=False)

    def _prune(self):
        cutoff = monotonic() - 64
        while self.closed and next(iter(self.closed.values()))[0] < cutoff:
            self.closed.popitem(last=False)

    def datagram_received(self, data, peer):
        if peer[0] != HOST or self.shutting_down:
            return
        try:
            request = SIPMessage.parse(data)
            method = request.validate_request()
            dialed = request.dialed
        except (ValueError, UnicodeError):
            return
        self._prune()
        key = (peer, request.call_id)
        dialog = self.dialogs.get(key)
        if method == "OPTIONS":
            self.send(response(request, 200), peer)
            return
        if method == "INVITE":
            if dialog:
                self.send(dialog.invite_reply if data == dialog.invite_raw else response(request, 481), peer)
            elif key in self.closed:
                _, _, _, original, final = self.closed[key]
                self.send(final if data == original and final else response(request, 481), peer)
            else:
                self._invite(request, data, peer, key, dialed)
            return
        if method == "ACK":
            if dialog and dialog.matches(request) and request.cseq[0] == dialog.invite.cseq[0]:
                dialog.acknowledge()
            return
        if method not in ("BYE", "CANCEL"):
            self.send(response(request, 405), peer)
            return
        if dialog is None:
            closed = self.closed.get(key)
            cached = None if closed is None else closed[1 if method == "BYE" else 2]
            self.send(cached[1] if cached and cached[0] == data else response(request, 481), peer)
            return
        if method == "BYE":
            self._bye(dialog, request, data)
        else:
            self._cancel(dialog, request, data)

    def _invite(self, request, data, peer, key, dialed):
        if self.expected_call_id is not None and (
            request.call_id != self.expected_call_id or dialed != self.expected_destination
            or self.dialogs or self.closed
        ):
            self.send(response(request,481),peer)
            return
        if header_tag(request.headers["to"]):
            self.send(response(request, 481), peer)
            return
        tenant = self.routes.resolve(dialed)
        if tenant is None:
            self.send(response(request, 404), peer)
            return
        try:
            if request.headers.get("content-type", "").lower() != "application/sdp":
                raise ValueError("Expected SDP")
            offer = parse_sdp(request.body)
        except (ValueError, UnicodeError):
            self.send(response(request, 488), peer)
            return
        if len(self.dialogs) >= self.settings.max_concurrent_sessions:
            self.send(response(request, 486), peer)
            return
        slot = session_slot(self.settings.max_concurrent_sessions)
        try:
            slot.__enter__()
        except SessionLimitError:
            self.send(response(request, 486), peer)
            return
        dialog = InboundDialog(self, request, data, peer, tenant, offer, slot)
        self.dialogs[key] = dialog
        self.send(dialog.invite_reply, peer)
        dialog.emit("call.dispatched", identity_verified=False, channel="sip_local")
        dialog.task = asyncio.create_task(dialog.run())
        dialog.task.add_done_callback(dialog.task_finished)

    def _bye(self, dialog, request, data):
        if dialog.bye and dialog.bye[0] == data:
            self.send(dialog.bye[1], dialog.peer)
            return
        if (dialog.state != "active" or not dialog.matches(request)
                or request.cseq[0] <= dialog.invite.cseq[0]):
            self.send(response(request, 481), dialog.peer)
            return
        reply = response(request, 200)
        dialog.bye = (data, reply)
        self.send(reply, dialog.peer)
        dialog.end("remote_bye")

    def _cancel(self, dialog, request, data):
        if dialog.cancel and dialog.cancel[0] == data:
            self.send(dialog.cancel[1], dialog.peer)
            return
        if (dialog.state != "pending" or request.cseq[0] != dialog.invite.cseq[0]
                or request.headers["via"] != dialog.invite.headers["via"]
                or request.headers["from"] != dialog.invite.headers["from"]
                or request.headers["to"] != dialog.invite.headers["to"]
                or request.dialed != dialog.invite.dialed):
            self.send(response(request, 481), dialog.peer)
            return
        reply = response(request, 200)
        dialog.cancel = (data, reply)
        dialog.invite_reply = response(dialog.invite, 487, tag=dialog.tag)
        self.send(reply, dialog.peer)
        self.send(dialog.invite_reply, dialog.peer)
        dialog.end("remote_cancel")

    async def close(self):
        self.shutting_down = True
        dialogs = list(self.dialogs.values())
        for dialog in dialogs:
            dialog.end("shutdown")
        if dialogs:
            await asyncio.gather(*(dialog.task for dialog in dialogs), return_exceptions=True)
        if self.transport:
            self.transport.close()
