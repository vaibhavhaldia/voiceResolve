"""Authorized local SIP outbound execution over durable call records."""

import asyncio
from dataclasses import replace
from hashlib import sha256
import struct

from ..business.service import BusinessError
from .calls import OutboundRequest, TERMINAL, authorize, load_call, report, reserve, transition
from .codecs import Codec
from .inbound import SIPGateway
from .probe import SIPProbe, SIPRejected


class CallStore:
    def __init__(self, toolkit):
        self.toolkit = toolkit

    def reserve(self, routes, request, approved):
        with self.toolkit.authenticated() as repo:
            return reserve(repo, routes, request, approved)

    def get(self, *, call_id=None, request_id=None):
        with self.toolkit.authenticated() as repo:
            return report(repo, call_id=call_id, request_id=request_id)

    def current(self, call_id):
        with self.toolkit.authenticated() as repo:
            authorize(repo)
            return load_call(repo._conn, repo.actor.tenant_id, call_id)["status"]

    def advance(self, call_id, status, detail):
        with self.toolkit.authenticated() as repo:
            authorize(repo)
            return transition(repo._conn, repo.actor.tenant_id, call_id, status, "outbound", detail)

    def check_dispatch_enabled(self):
        from .operations import require_enabled
        with self.toolkit.authenticated() as repo:
            require_enabled(repo)

    def handoff(self, call_id, turn, summary):
        from .handoff import queue_handoff
        with self.toolkit.authenticated() as repo:
            return queue_handoff(repo, call_id, turn, summary)

    def recording_allowed(self, call_id):
        from .recordings import allowed
        with self.toolkit.authenticated() as repo:
            return allowed(repo, call_id)

    def save_recording(self, call_id, audio):
        from .recordings import save
        with self.toolkit.authenticated() as repo:
            return save(repo, call_id, audio)

    def cancel(self, *, call_id=None, request_id=None):
        with self.toolkit.authenticated() as repo:
            row = report(repo, call_id=call_id, request_id=request_id)
            call, applied = transition(repo._conn, repo.actor.tenant_id, row["call_id"],
                                       "cancel_requested", "operator", "operator_cancel")
            return {"call_id": call["call_id"], "status": call["status"], "applied": applied}


def request_for(request_id, destination, codec, mode, max_seconds, audio, *, recording_retention_days=None):
    digest = sha256(struct.pack("!II", audio.sample_rate, audio.channels) + audio.pcm).hexdigest()
    return OutboundRequest(request_id, destination, codec, mode, max_seconds, digest, recording_retention_days)


async def run_outbound(store, routes, request, approved, audio, settings, build_worker):
    settings.validate_local_policy()
    if (not 1 <= request.max_seconds <= settings.max_call_seconds
            or not 0 < audio.duration_seconds <= min(settings.vad_max_utterance_seconds, request.max_seconds)):
        raise BusinessError(422, "invalid_outbound_duration")
    admission = asyncio.create_task(asyncio.to_thread(store.reserve, routes, request, approved))
    try:
        call, created = await asyncio.shield(admission)
    except asyncio.CancelledError:
        # A cancelled waiter cannot cancel the synchronous database transaction.
        # If admission committed, close that call record without ever dispatching.
        call, created = await admission
        if created:
            await asyncio.to_thread(store.advance, call["call_id"], "cancelled", "before_local_dispatch")
        raise
    call_id = call["call_id"]
    if not created:
        return {"created": False, "call": await asyncio.to_thread(store.get, call_id=call_id)}, None

    settings = replace(settings, max_call_seconds=request.max_seconds)
    gateway = None
    recorder = None
    probe_task = None
    watch_task = None
    result = None
    final_state = "failed"
    detail = "local_transport_failure"
    interrupted = False

    async def answered():
        await asyncio.to_thread(store.advance, call_id, "answered", "sip_200_invite")

    async def queue_handoff(turn, summary):
        await asyncio.to_thread(store.handoff, call_id, turn, summary)

    async def watch():
        while True:
            state = await asyncio.to_thread(store.current, call_id)
            if recorder is not None and recorder.enabled and not await asyncio.to_thread(store.recording_allowed, call_id):
                recorder.revoke()
            if state == "cancel_requested" or state in TERMINAL:
                return state
            await asyncio.sleep(.25)

    try:
        async with asyncio.timeout(request.max_seconds):
            # Recheck a cancellation that raced with admission, before opening any media socket.
            initial_state = await asyncio.to_thread(store.current, call_id)
            if initial_state != "dialing":
                final_state = "cancelled" if initial_state == "cancel_requested" else initial_state
                detail = "before_local_dispatch"
            else:
                await asyncio.to_thread(store.check_dispatch_enabled)
                if request.recording_retention_days is not None and await asyncio.to_thread(store.recording_allowed, call_id):
                    from .recordings import RecordingBuffer
                    recorder = RecordingBuffer(settings.max_call_seconds)
                gateway = SIPGateway(settings, routes, build_worker(settings, request.provider_mode),
                                     expected_call_id=str(call_id), expected_destination=request.destination,
                                     handoff_queue=queue_handoff,
                                     recorder=recorder)
                await gateway.start()
                probe = SIPProbe(settings, request.destination, gateway.port, Codec[request.codec])
                probe.call_id = str(call_id)
                probe_task = asyncio.create_task(probe.run(audio, on_answered=answered))
                watch_task = asyncio.create_task(watch())
                done, _ = await asyncio.wait((probe_task, watch_task), return_when=asyncio.FIRST_COMPLETED)
                if probe_task in done:
                    result = await probe_task
                    final_state, detail = "completed", "sip_200_bye"
                else:
                    state = await watch_task
                    final_state, detail = "cancelled", "operator_cancelled"
                    if state in TERMINAL:
                        final_state, detail = state, "provider_terminal"
    except BusinessError as error:
        final_state, detail = ("cancelled", error.code) if error.code == "operation_disabled" else ("failed", "local_transport_failure")
    except SIPRejected as error:
        final_state = "rejected" if 400 <= error.status < 500 else "failed"
        detail = f"sip_{error.status}"
    except TimeoutError:
        final_state, detail = "timed_out", "local_call_deadline"
    except asyncio.CancelledError:
        final_state, detail = "cancelled", "local_interrupted"
        interrupted = True
    except Exception:
        # The attempted dispatch has a durable record; never retry a potentially active call automatically.
        final_state, detail = "failed", "local_transport_failure"
    finally:
        tasks = [task for task in (probe_task, watch_task) if task is not None]
        for task in tasks:
            if not task.done():
                task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        if gateway:
            await gateway.close()
        await asyncio.to_thread(store.advance, call_id, final_state, detail)
        if recorder is not None:
            try:
                captured = recorder.audio()
                if captured is not None:
                    await asyncio.to_thread(store.save_recording, call_id, captured)
            finally:
                recorder.revoke()

    if interrupted:
        raise asyncio.CancelledError
    return {"created": True, "call": await asyncio.to_thread(store.get, call_id=call_id)}, result
