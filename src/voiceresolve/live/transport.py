"""Endpointed input and streamed sentence audio over LiveKit WebRTC tracks."""

import asyncio
from collections.abc import Awaitable, Callable
import re

import numpy as np
from time import perf_counter

from livekit import rtc

from ..audio import normalize
from ..contracts import Audio, Event, Turn, VoiceReply
from .media import FRAME_MS, FRAME_SAMPLES, SAMPLE_RATE, FrameBuffer, PCMFramer, audio_frames
from .vad import Endpoint, NoSpeechError, SpeechEndpoint
from .incremental import IncrementalSTT
from .rooms import LiveSettings, RoomScope, join_token
from .worker import VoiceWorker
from .lifecycle import LiveTimeoutError, ResponseOutput, SessionLimitError, session_slot

REPLY_COMPLETE_TOPIC = "voiceresolve.reply.complete"
REPLY_INTERRUPTED_TOPIC = "voiceresolve.reply.interrupted"


class AudioReceiver:
    """Accept one audio track from the expected participant in the scoped room."""

    def __init__(self, room: rtc.Room, identity: str, prefix: str, max_seconds: int,
                 buffer_frames: int = 50, *, allow_stream: bool = False, continuous: bool = False,
                 on_first_audio: Callable[[], None] = lambda: None) -> None:
        self._room = room
        self._identity = identity
        self._prefix = prefix
        self._max_samples = max_seconds * SAMPLE_RATE
        self.buffer = FrameBuffer(buffer_frames)
        self._ready = asyncio.get_running_loop().create_future()
        self._stream = None
        self._publication_sid = None
        self._ended = asyncio.Event()
        self._allow_stream = allow_stream
        self._continuous = continuous
        self._producer: asyncio.Task | None = None
        self._carry_pcm = b""
        self._streaming = False
        self._completion = asyncio.Event()
        self.first_audio = asyncio.Event()
        self._on_first_audio = on_first_audio
        self.interrupted = False
        self._closed = False
        self.complete = False
        room.on("track_subscribed", self._subscribed)
        room.on("track_unsubscribed", self._unsubscribed)
        if allow_stream:
            room.on("data_received", self._data_received)

    def _subscribed(self, track, publication, participant) -> None:
        if (
            self._ready.done() or participant.identity != self._identity
            or track.kind != rtc.TrackKind.KIND_AUDIO
            or publication.source != rtc.TrackSource.SOURCE_MICROPHONE
        ):
            return
        match = re.fullmatch(self._prefix + r"-(\d{1,10})", publication.name)
        if self._continuous:
            if publication.name != "utterance-stream":
                return
            samples = None
        elif self._allow_stream and publication.name == "reply-stream":
            self._streaming = True
            samples = None
        elif match:
            samples = int(match.group(1))
        else:
            return
        if samples is not None and not 0 < samples <= self._max_samples:
            self._ready.set_exception(ValueError("Live track duration is outside the permitted range"))
            return
        self._publication_sid = publication.sid
        self._stream = rtc.AudioStream.from_track(
            track=track, sample_rate=SAMPLE_RATE, num_channels=1,
            frame_size_ms=FRAME_MS, capacity=max(100, self.buffer.capacity * 2),
        )
        self._ready.set_result(samples)

    def _unsubscribed(self, track, publication, participant) -> None:
        if participant.identity == self._identity and publication.sid == self._publication_sid:
            self._ended.set()
            if self._continuous:
                self.buffer.close(RuntimeError("Live microphone track disconnected"))

    def _data_received(self, packet) -> None:
        if (packet.participant is None or packet.participant.identity != self._identity
                or packet.topic not in {REPLY_COMPLETE_TOPIC, REPLY_INTERRUPTED_TOPIC}
                or packet.kind != rtc.DataPacketKind.KIND_RELIABLE):
            return
        try:
            sid = packet.data.decode("ascii")
        except UnicodeDecodeError:
            return
        if sid == self._publication_sid and self._streaming and not self._completion.is_set():
            self.interrupted = packet.topic == REPLY_INTERRUPTED_TOPIC
            self._completion.set()

    @property
    def reply_completed(self) -> bool:
        return self._completion.is_set()

    async def wait_for_track(self) -> None:
        await asyncio.shield(self._ready)

    async def wait_for_end(self) -> None:
        if self._streaming:
            await self._completion.wait()
        await self._ended.wait()

    async def _produce(self, samples: int | None) -> None:
        remaining = samples * 2 if samples is not None else self._max_samples * 2
        framer = PCMFramer()
        try:
            async for event in self._stream:
                frame = event.frame
                if frame.sample_rate != SAMPLE_RATE or frame.num_channels != 1:
                    raise ValueError("Unexpected LiveKit audio format")
                data = frame.data.cast("B")
                if samples is None and len(data) > remaining:
                    raise ValueError("Live media exceeded duration limit")
                pcm = bytes(data[:remaining])
                if (samples is None and pcm and not self.first_audio.is_set()
                        and np.max(np.abs(np.frombuffer(pcm, dtype="<i2").astype(np.int32))) > 500):
                    self.first_audio.set()
                    self._on_first_audio()
                remaining -= len(pcm)
                for chunk in framer.push(pcm):
                    self.buffer.put(chunk)
                if remaining == 0 and samples is not None:
                    tail = framer.finish()
                    if tail:
                        self.buffer.put(tail)
                    self.buffer.close()
                    return
            if self._continuous:
                raise RuntimeError("Live microphone track disconnected")
            if samples is not None:
                raise RuntimeError("Live audio track ended before the declared duration")
            tail = framer.finish()
            if tail:
                self.buffer.put(tail)
            self.buffer.close()
        except Exception as error:
            self.buffer.close(error)

    async def receive(
        self, detector: SpeechEndpoint | None = None,
        incremental: IncrementalSTT | None = None,
    ) -> Audio | Endpoint:
        samples = await self._ready
        if self._continuous:
            if self._producer is None:
                self._producer = asyncio.create_task(self._produce(samples))
            producer = self._producer
        else:
            producer = asyncio.create_task(self._produce(samples))
        completion = None
        if samples is None and not self._continuous:
            async def stop_after_completion():
                await self.wait_for_end()
                producer.cancel()
                await asyncio.gather(producer, return_exceptions=True)
                self.buffer.close()

            completion = asyncio.create_task(stop_after_completion())
        pcm = bytearray()
        try:
            while True:
                if self._carry_pcm:
                    frame, self._carry_pcm = self._carry_pcm, b""
                else:
                    frame = await self.buffer.get()
                if frame is None:
                    break
                if detector is None:
                    pcm.extend(frame)
                else:
                    if self._continuous and len(frame) > detector.bytes_until_window:
                        size = detector.bytes_until_window
                        frame, self._carry_pcm = frame[:size], frame[size:]
                    endpoint = detector.push(frame)
                    if endpoint is not None:
                        self.complete = True
                        return endpoint
                    if incremental is not None:
                        incremental.observe(detector)
            result = Audio(bytes(pcm), SAMPLE_RATE) if detector is None else detector.finish()
            if isinstance(result, Audio) and not result.pcm:
                raise RuntimeError("Live reply contained no audio")
            self.complete = True
            return result
        finally:
            if not self._continuous:
                producer.cancel()
                if completion is not None:
                    completion.cancel()
                await asyncio.gather(*(task for task in (producer, completion) if task is not None),
                                     return_exceptions=True)

    async def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self.buffer.close()
        self._room.off("track_subscribed", self._subscribed)
        self._room.off("track_unsubscribed", self._unsubscribed)
        if self._allow_stream:
            self._room.off("data_received", self._data_received)
        if not self._ready.done():
            self._ready.cancel()
        elif not self._ready.cancelled():
            self._ready.exception()
        if self._producer is not None:
            self._producer.cancel()
            await asyncio.gather(self._producer, return_exceptions=True)
        if self._stream is not None:
            await self._stream.aclose()


async def publish_audio(room: rtc.Room, audio: Audio, prefix: str) -> None:
    audio = normalize(audio, SAMPLE_RATE)
    source = rtc.AudioSource(SAMPLE_RATE, 1, queue_size_ms=200)
    track = rtc.LocalAudioTrack.create_audio_track(f"{prefix}-{len(audio.pcm) // 2}", source)
    publication = None
    try:
        publication = await room.local_participant.publish_track(
            track, rtc.TrackPublishOptions(source=rtc.TrackSource.SOURCE_MICROPHONE, dtx=False),
        )
        await publication.wait_for_subscription()
        # Pad the final codec frame and send a short silent tail to drain WebRTC jitter.
        for pcm in audio_frames(audio, pad=True):
            await source.capture_frame(rtc.AudioFrame(pcm, SAMPLE_RATE, 1, FRAME_SAMPLES))
        silence = rtc.AudioFrame(bytes(FRAME_SAMPLES * 2), SAMPLE_RATE, 1, FRAME_SAMPLES)
        for _ in range(10):
            await source.capture_frame(silence)
        await source.wait_for_playout()
    finally:
        try:
            if publication is not None and room.isconnected():
                await room.local_participant.unpublish_track(publication.sid)
        finally:
            await source.aclose()


async def _run_session(
    settings: LiveSettings, scope: RoomScope, role: str, receiver: AudioReceiver,
    room: rtc.Room, operation: Callable[[], Awaitable], timeout: float,
    *, receivers: list[AudioReceiver] | None = None,
    on_peer_lost: Callable[[], None] = lambda: None,
):
    disconnected = asyncio.Event()
    receivers = receivers if receivers is not None else [receiver]
    peer = "user" if role == "worker" else "worker"

    @room.on("disconnected")
    def on_disconnect(_reason):
        on_peer_lost()
        disconnected.set()

    @room.on("participant_disconnected")
    def on_peer_disconnect(participant):
        if participant.identity == peer:
            last = receivers[-1]
            if role == "user" and (last.reply_completed or (last.complete and not last._streaming)):
                for item in receivers:
                    if item.reply_completed or item.complete:
                        item._ended.set()
            else:
                on_peer_lost()
                disconnected.set()

    task = disconnect_task = None
    try:
        async with asyncio.timeout(timeout):
            await room.connect(settings.url, join_token(settings, scope, role))
            task = asyncio.create_task(operation())
            disconnect_task = asyncio.create_task(disconnected.wait())
            done, _ = await asyncio.wait((task, disconnect_task), return_when=asyncio.FIRST_COMPLETED)
            if task in done:
                return await task
            raise RuntimeError("LiveKit peer or room disconnected")
    finally:
        for pending in (task, disconnect_task):
            if pending is not None and not pending.done():
                pending.cancel()
        await asyncio.gather(*(t for t in (task, disconnect_task) if t is not None),
                             return_exceptions=True)
        try:
            for item in receivers:
                await item.close()
        finally:
            await room.disconnect()


class StreamingPublisher:
    """One reply track and one ordered audio source for all synthesized sentences."""

    def __init__(self, room: rtc.Room, turn: Turn, emit: Callable[[Event], None],
                 started: float) -> None:
        self.room = room
        self.turn = turn
        self.emit = emit
        self.started = started
        self.source = None
        self.publication = None
        self.framer = PCMFramer()
        self.first_frame = True
        self.active = True
        self.finished = False
        self.drained = False
        self.interrupted = False
        self.submitted_samples = 0
        self.invalidated_at: float | None = None

    def invalidate(self, *, interrupted: bool = False, related_turn: Turn | None = None) -> None:
        if not self.active or self.finished:
            return
        started = perf_counter()
        self.invalidated_at = started
        self.active = False
        self.interrupted = interrupted
        queued = self.source.queued_duration if self.source is not None else 0
        if self.source is not None:
            self.source.clear_queue()
        if interrupted:
            self.emit(Event(self.turn, "playback.interrupted", (perf_counter() - started) * 1000,
                            related_turn_id=related_turn.turn_id if related_turn else None,
                            submitted_audio_ms=self.submitted_samples * 1000 / SAMPLE_RATE,
                            estimated_played_ms=max(0, self.submitted_samples / SAMPLE_RATE - queued) * 1000))

    def _check_active(self) -> None:
        if not self.active:
            raise asyncio.CancelledError("Stale voice response")

    async def _capture(self, pcm: bytes) -> None:
        self._check_active()
        await self.source.capture_frame(rtc.AudioFrame(pcm, SAMPLE_RATE, 1, FRAME_SAMPLES))
        self._check_active()
        self.submitted_samples += FRAME_SAMPLES
        if self.first_frame:
            self.first_frame = False
            self.emit(Event(self.turn, "playback.first_frame", (perf_counter() - self.started) * 1000))

    async def send(self, audio: Audio) -> None:
        self._check_active()
        if self.source is None:
            self.source = rtc.AudioSource(SAMPLE_RATE, 1, queue_size_ms=200)
            track = rtc.LocalAudioTrack.create_audio_track("reply-stream", self.source)
            publish = asyncio.create_task(self.room.local_participant.publish_track(
                track, rtc.TrackPublishOptions(source=rtc.TrackSource.SOURCE_MICROPHONE, dtx=False),
            ))
            try:
                self.publication = await asyncio.shield(publish)
            except asyncio.CancelledError:
                self.publication = await publish
                raise
            self._check_active()
            await self.publication.wait_for_subscription()
        for pcm in self.framer.push(audio.pcm):
            await self._capture(pcm)

    async def finish(self) -> None:
        self._check_active()
        if self.publication is None:
            raise RuntimeError("No reply track was published")
        tail = self.framer.finish(pad=True)
        if tail:
            await self._capture(tail)
        for _ in range(10):
            await self._capture(bytes(FRAME_SAMPLES * 2))
        await self.source.wait_for_playout()
        self._check_active()
        self.drained = True
        # The reliable completion marker distinguishes a finished reply from a failed partial stream.
        await self.room.local_participant.publish_data(
            self.publication.sid, reliable=True, destination_identities=["user"],
            topic=REPLY_COMPLETE_TOPIC,
        )
        self.finished = True

    async def close(self) -> None:
        if self.source is None:
            return
        try:
            if not self.finished:
                self.source.clear_queue()
            if self.publication is not None and self.room.isconnected():
                if self.interrupted:
                    await self.room.local_participant.publish_data(
                        self.publication.sid, reliable=True, destination_identities=["user"],
                        topic=REPLY_INTERRUPTED_TOPIC,
                    )
                await self.room.local_participant.unpublish_track(self.publication.sid)
                if self.interrupted and self.invalidated_at is not None:
                    self.emit(Event(self.turn, "playback.track_unpublished",
                                    (perf_counter() - self.invalidated_at) * 1000))
        finally:
            await self.source.aclose()


async def run_worker(
    settings: LiveSettings, scope: RoomScope, worker: VoiceWorker, on_connected: Callable[[], None],
    *, continuous: bool = False, on_reply: Callable[[VoiceReply], None] = lambda _: None,
    reply_received: asyncio.Event | None = None,
):
    room = rtc.Room()
    config = worker.settings

    def new_receiver():
        return AudioReceiver(room, "user", "utterance", config.max_call_seconds,
                             config.media_buffer_frames, continuous=continuous)

    receiver = new_receiver()
    active_task = None
    publisher = None
    current_turn = worker.conversation.session.new_turn()

    async def capture(item, turn, incremental, idle, idle_after_reply):
        try:
            async with asyncio.timeout(config.live_idle_timeout_seconds if idle else None):
                await item.wait_for_track()
        except TimeoutError:
            raise LiveTimeoutError("idle", turn) from None
        try:
            initial_timeout = None if continuous and not idle else config.live_speech_timeout_seconds
            async with asyncio.timeout(initial_timeout) as deadline:
                speech_seen = False

                def on_speech(offset):
                    nonlocal speech_seen
                    speech_seen = True
                    deadline.reschedule(None)
                    worker.emit(Event(turn, "vad.speech_started", audio_offset_ms=offset))
                    if active_task is not None and not active_task.done() and not publisher.drained:
                        worker.emit(Event(publisher.turn, "barge_in.detected",
                                          elapsed_ms=detector.processed_samples * 1000 / SAMPLE_RATE - offset,
                                          related_turn_id=turn.turn_id, audio_offset_ms=offset))
                        publisher.invalidate(interrupted=True, related_turn=turn)
                        active_task.cancel()
                        worker.emit(Event(publisher.turn, "turn.interrupted", related_turn_id=turn.turn_id))

                detector = SpeechEndpoint(config, on_start=on_speech)

                async def start_idle_deadline():
                    await idle_after_reply.wait()
                    if not speech_seen:
                        deadline.reschedule(asyncio.get_running_loop().time() + config.live_idle_timeout_seconds)

                watcher = asyncio.create_task(start_idle_deadline()) if continuous and not idle else None
                try:
                    return await item.receive(detector, incremental)
                finally:
                    if watcher is not None:
                        watcher.cancel()
                        await asyncio.gather(watcher, return_exceptions=True)
        except TimeoutError:
            raise LiveTimeoutError("idle" if idle_after_reply.is_set() else "speech", turn) from None

    async def respond(endpoint, turn, incremental, output):
        sink = ResponseOutput(worker, turn, output.send)
        filler = asyncio.create_task(sink.maybe_fill(lambda: incremental.language))

        async def generate():
            await incremental.finish()
            return await worker.handle(endpoint.audio, turn=turn, on_audio=sink.send_main,
                                       on_audio_done=output.finish)

        generation = asyncio.create_task(generate())
        try:
            done, _ = await asyncio.wait((generation,), timeout=config.live_response_timeout_seconds)
            if generation not in done:
                output.invalidate()
                raise LiveTimeoutError("response", turn)
            return await generation
        except TimeoutError as error:
            if isinstance(error, LiveTimeoutError):
                raise
            raise LiveTimeoutError("response", turn) from None
        finally:
            if not output.finished:
                output.invalidate()
            filler.cancel()
            if not generation.done():
                generation.cancel()
            await asyncio.gather(filler, generation, return_exceptions=True)
            await incremental.cancel()
            await output.close()

    async def operation():
        nonlocal active_task, publisher, current_turn
        on_connected()
        item = receiver
        capture_task = None
        incremental = None
        last_result = None

        async def complete_response():
            nonlocal active_task, publisher, last_result
            last_result = await active_task
            on_reply(last_result)
            if reply_received is not None:
                await reply_received.wait()
            active_task = None
            publisher = None
            return last_result

        try:
            for attempt in range(config.live_max_utterances):
                if attempt:
                    current_turn = worker.conversation.session.new_turn()
                turn = current_turn
                incremental = IncrementalSTT(worker.stt, turn, worker.emit, config.stt_partial_interval_ms)
                idle_after_reply = asyncio.Event()
                capture_task = asyncio.create_task(capture(
                    item, turn, incremental, active_task is None, idle_after_reply,
                ))
                if active_task is not None:
                    done, _ = await asyncio.wait((capture_task, active_task), return_when=asyncio.FIRST_COMPLETED)
                    if active_task in done and not publisher.interrupted:
                        result = await complete_response()
                        if not continuous:
                            return result
                        idle_after_reply.set()
                try:
                    endpoint = await capture_task
                except (NoSpeechError, TimeoutError) as error:
                    await incremental.cancel()
                    worker.emit(Event(turn, "vad.no_speech",
                                      reason=f"{error.reason}_timeout" if isinstance(error, LiveTimeoutError) else "track_end"))
                    if continuous or active_task is None or publisher.interrupted:
                        raise
                    await item.close()
                    item = new_receiver()
                    continue
                except Exception as error:
                    worker.emit(Event(turn, "media.failed", error_type=type(error).__name__))
                    raise
                if not continuous:
                    await item.close()
                if active_task is not None:
                    if not publisher.interrupted:
                        result = await complete_response()
                        if not continuous:
                            return result
                    else:
                        await asyncio.gather(active_task, return_exceptions=True)
                worker.emit(Event(turn, "vad.speech_ended", audio_offset_ms=endpoint.speech_end_ms,
                                  reason=endpoint.reason))
                worker.emit(Event(turn, "vad.endpoint", audio_offset_ms=endpoint.endpoint_ms,
                                  elapsed_ms=endpoint.endpoint_ms - endpoint.speech_end_ms, reason=endpoint.reason))
                publisher = StreamingPublisher(room, turn, worker.emit, perf_counter())
                active_task = asyncio.create_task(respond(endpoint, turn, incremental, publisher))
                incremental = None  # Ownership transferred to the response task.
                if attempt + 1 == config.live_max_utterances:
                    worker.emit(Event(turn, "session.limit", reason="utterances"))
                    return await complete_response()
                if not continuous:
                    item = new_receiver()
            worker.emit(Event(current_turn, "session.limit", reason="utterances"))
            if active_task is not None and not publisher.interrupted:
                return await complete_response()
            return last_result
        finally:
            if active_task is not None and not active_task.done():
                publisher.invalidate()
                active_task.cancel()
            if capture_task is not None and not capture_task.done():
                capture_task.cancel()
                await asyncio.gather(capture_task, return_exceptions=True)
            if incremental is not None:
                await incremental.cancel()
            if active_task is not None:
                await asyncio.gather(active_task, return_exceptions=True)
            await item.close()

    try:
        with session_slot(config.max_concurrent_sessions):
            return await _run_session(
                settings, scope, "worker", receiver, room, operation, config.max_call_seconds,
                on_peer_lost=lambda: publisher.invalidate() if publisher is not None else None,
            )
    except LiveTimeoutError as error:
        worker.emit(Event(error.turn, "session.timeout", reason=error.reason))
        raise
    except TimeoutError:
        worker.emit(Event(publisher.turn if publisher and not publisher.finished else current_turn,
                          "session.timeout", reason="session_deadline"))
        raise
    except asyncio.CancelledError:
        worker.emit(Event(publisher.turn if publisher else current_turn, "session.disconnected", reason="cancelled"))
        raise
    except SessionLimitError:
        worker.emit(Event(current_turn, "session.limit", reason="concurrent_sessions"))
        await receiver.close()
        raise
    except RuntimeError as error:
        if "disconnected" in str(error):
            worker.emit(Event(current_turn, "session.disconnected"))
        raise


async def run_probe(
    settings: LiveSettings, scope: RoomScope, audio: Audio, max_seconds: int,
    *, silence_ms: int = 500, buffer_frames: int = 50,
    interrupt: Audio | None = None, interrupt_after: float = 0.25,
    on_first_audio: Callable[[], None] = lambda: None,
    on_reply_received: Callable[[], None] = lambda: None,
) -> Audio:
    if not 0 <= interrupt_after <= 10:
        raise ValueError("Interrupt delay must be between zero and ten seconds")

    def prepare(clip: Audio) -> Audio:
        if not 0 < clip.duration_seconds <= max_seconds:
            raise ValueError("Input duration is outside the permitted range")
        clip = normalize(clip, SAMPLE_RATE)
        tail_samples = min((silence_ms + 400) * SAMPLE_RATE // 1000,
                           max(0, max_seconds * SAMPLE_RATE - len(clip.pcm) // 2))
        return Audio(clip.pcm + bytes(tail_samples * 2), SAMPLE_RATE)

    audio = prepare(audio)
    interrupt = prepare(interrupt) if interrupt is not None else None
    room = rtc.Room()
    receiver = AudioReceiver(room, "worker", "reply", max_seconds, buffer_frames, allow_stream=True,
                             on_first_audio=on_first_audio)
    receivers = [receiver]

    async def collect(output):
        result = await output.receive()
        await output.wait_for_end()
        return result

    async def operation():
        first = asyncio.create_task(collect(receiver))
        second = None
        try:
            await publish_audio(room, audio, "utterance")
            if interrupt is None:
                result = await first
                if receiver.interrupted:
                    raise RuntimeError("Reply interrupted")
                on_reply_received()
                return result
            await receiver.first_audio.wait()
            await asyncio.sleep(interrupt_after)
            replacement = AudioReceiver(room, "worker", "reply", max_seconds, buffer_frames, allow_stream=True)
            receivers.append(replacement)
            second = asyncio.create_task(collect(replacement))
            await publish_audio(room, interrupt, "utterance")
            await first
            if not receiver.interrupted:
                raise RuntimeError("First response finished before barge-in")
            result = await second
            if replacement.interrupted:
                raise RuntimeError("Replacement response interrupted")
            return result
        finally:
            for task in (first, second):
                if task is not None and not task.done():
                    task.cancel()
            await asyncio.gather(*(task for task in (first, second) if task is not None),
                                 return_exceptions=True)

    return await _run_session(settings, scope, "user", receiver, room, operation, max_seconds,
                              receivers=receivers)
