"""Controlled evaluation adapters over the production conversation and LiveKit paths."""

import asyncio
from collections import Counter
from datetime import datetime, timezone
import hashlib
from dataclasses import replace
import math
import struct
from uuid import uuid4

from ..audio import read_wav
from ..config import Settings
from ..context import Conversation
from ..contracts import Audio, Event, Transcript
from ..live.rooms import LiveSettings, RoomScope
from ..live.vad import NoSpeechError, detect_endpoint
from ..prompts import SYSTEM_PROMPT
from .assertions import Evidence, evaluate_assertions, verdict
from .judge import ModelJudge, judge_payload
from .telemetry import TurnTrace, aggregate_latency, aggregate_usage, usage_report
from .metrics import NORMALIZATION, aggregate_metrics, transcript_metrics, vad_metrics
from .registry import Dataset, sha256_file
from .schema import AudioInput, EvalCase, TextInput


class ScriptedSTT:
    """Fixture transcript for a deterministic wiring test."""

    def __init__(self, text: str, language: str):
        self.text = text
        self.language = "hi" if language == "hi" else "en"

    async def transcribe(self, audio, turn):
        return Transcript(self.text, self.language)

    async def transcribe_partial(self, audio, turn):
        return Transcript("", self.language)


class FakeLLM:
    async def generate(self, messages, turn):
        previous = sum(message.role == "user" for message in messages)
        return f"Simulated reply for user turn {previous}."


class FakeTTS:
    async def synthesize(self, text, turn):
        pcm = b"".join(struct.pack("<h", int(2000 * math.sin(index * math.tau * 440 / 16000)))
                       for index in range(3200))
        return Audio(pcm, 16000)


class CapturedSTT:
    """Keep the final provider transcript even if generation or synthesis fails."""

    def __init__(self, provider):
        self.provider = provider
        self.final: Transcript | None = None

    async def transcribe(self, audio, turn):
        self.final = await self.provider.transcribe(audio, turn)
        return self.final

    async def transcribe_partial(self, audio, turn):
        decode = getattr(self.provider, "transcribe_partial", self.provider.transcribe)
        return await decode(audio, turn)


class Replay:
    def __init__(self, settings: Settings, provider_mode: str, adapter: str,
                 live: LiveSettings | None = None, *, judge: ModelJudge | None = None):
        self.settings = settings
        self.adapter = adapter
        self.provider_mode = provider_mode
        self.live = live
        self.judge = judge
        self.usage = {}
        if provider_mode == "local":
            from ..providers.whisper import WhisperSTT
            from ..providers.ollama import OllamaLLM
            from ..providers.platform import PlatformTTS
            self.stt = WhisperSTT(settings)
            self.llm = OllamaLLM(settings, usage_sink=self._record_usage)
            self.tts = PlatformTTS(settings)
        elif provider_mode == "fake":
            self.stt, self.llm, self.tts = None, FakeLLM(), FakeTTS()
        else:
            raise ValueError("Unknown provider mode")
        if adapter not in {"offline", "webrtc"} or (adapter == "webrtc" and live is None):
            raise ValueError("WebRTC replay requires local LiveKit settings")

    def _record_usage(self, turn, usage):
        self.usage[turn.turn_id] = usage

    async def offline_audio(self, conversation, audio, stt, events):
        if not 0 < audio.duration_seconds <= self.settings.max_call_seconds:
            raise ValueError("Input duration is outside the permitted range")
        turn = conversation.session.new_turn()
        try:
            endpoint = detect_endpoint(audio, self.settings)
        except NoSpeechError:
            events.append(Event(turn, "vad.no_speech", reason="track_end"))
            raise
        events.extend((
            Event(turn, "vad.speech_started", audio_offset_ms=endpoint.speech_start_ms),
            Event(turn, "vad.speech_ended", audio_offset_ms=endpoint.speech_end_ms, reason=endpoint.reason),
            Event(turn, "vad.endpoint", audio_offset_ms=endpoint.endpoint_ms, reason=endpoint.reason,
                  elapsed_ms=endpoint.endpoint_ms - endpoint.speech_end_ms),
        ))
        async with asyncio.timeout(self.settings.timeout_seconds * 3):
            return await conversation.voice_reply(
                endpoint.audio, stt, self.llm, self.tts, events.append,
                turn=turn, max_seconds=self.settings.max_call_seconds,
                sample_rate=self.settings.stt_sample_rate,
            )

    async def webrtc_audio(self, scope, audio, stt, events):
        from ..live.rooms import create_room, delete_room
        from ..live.transport import run_probe, run_worker
        from ..live.worker import VoiceWorker

        # One published utterance and one collected reply per controlled room.
        config = replace(self.settings, live_max_utterances=1)
        worker = VoiceWorker(config, scope, stt, self.llm, self.tts, events.append)
        ready = asyncio.Event()
        reply_received = asyncio.Event()
        tasks = []
        created = False
        try:
            await create_room(self.live, scope)
            created = True
            worker_task = asyncio.create_task(run_worker(self.live, scope, worker, ready.set,
                                                         reply_received=reply_received))
            ready_task = asyncio.create_task(ready.wait())
            tasks.extend((worker_task, ready_task))
            done, _ = await asyncio.wait(tasks, timeout=config.max_call_seconds,
                                         return_when=asyncio.FIRST_COMPLETED)
            if worker_task in done:
                await worker_task
                raise RuntimeError("Worker exited before probe connected")
            if ready_task not in done:
                raise TimeoutError("Worker connection timed out")
            probe_task = asyncio.create_task(run_probe(
                self.live, scope, audio, config.max_call_seconds,
                silence_ms=config.vad_silence_ms, buffer_frames=config.media_buffer_frames,
                on_first_audio=events.on_probe_first_audio, on_reply_received=reply_received.set,
            ))
            tasks.append(probe_task)
            # Prioritize worker errors (including no speech) over peer disconnects.
            done, _ = await asyncio.wait((worker_task, probe_task), return_when=asyncio.FIRST_EXCEPTION)
            if worker_task in done:
                reply = await worker_task
            else:
                await probe_task
                reply = await worker_task
            received = await probe_task
            return reply, received.duration_seconds * 1000
        finally:
            for task in tasks:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            if created:
                await delete_room(self.live, scope)

    async def run_case(self, dataset: Dataset, case: EvalCase) -> dict:
        scope = RoomScope("agentbench", uuid4().hex)
        conversation = Conversation(scope.session, SYSTEM_PROMPT, self.settings.max_context_turns)
        result = {
            "case_id": case.case_id, "language": case.language, "split": case.split,
            "scenario": case.scenario, "tags": case.tags, "session_id": scope.session_id,
            "turns": [],
        }
        unsupported = self.adapter == "webrtc" and (
            len(case.turns) != 1 or not isinstance(case.turns[0].input, AudioInput))
        blocked = False
        history = []
        prior_user_text = []
        for index, case_turn in enumerate(case.turns, 1):
            item = case_turn.input
            turn = {"index": index, "input_kind": item.kind, "status": "skipped",
                    "transcript": None, "reply": None, "received_audio_ms": None,
                    "transcript_metrics": None, "vad_metrics": None,
                    "assertions": {"status": "skipped", "checks": []},
                    "judge": None, "verdict": "skipped", "trace": None, "latency": None,
                    "usage": usage_report(None, attempted=False, local=self.provider_mode == "local")}
            result["turns"].append(turn)
            if unsupported or blocked:
                turn["reason"] = ("WebRTC supports one audio utterance per case" if unsupported
                                  else "Previous turn did not complete")
                continue
            events = TurnTrace()
            capture = None
            prior_user_text.append(item.text if isinstance(item, TextInput) else item.reference_transcript)
            user_message = {"role": "user", "content": prior_user_text[-1]}
            try:
                if isinstance(item, TextInput):
                    async with asyncio.timeout(self.settings.timeout_seconds):
                        turn["reply"] = await conversation.reply(self.llm, item.text, events.append)
                else:
                    audio = read_wav(dataset.audio_path(item), max_seconds=self.settings.max_call_seconds)
                    capture = CapturedSTT(self.stt or ScriptedSTT(item.reference_transcript, case.language))
                    if self.adapter == "offline":
                        reply = await self.offline_audio(conversation, audio, capture, events)
                    else:
                        reply, turn["received_audio_ms"] = await self.webrtc_audio(scope, audio, capture, events)
                    turn["reply"] = reply.text
                    turn["reply_audio_ms"] = reply.audio.duration_seconds * 1000
                turn["status"] = "completed"
            except NoSpeechError:
                turn["status"] = "no_speech"
                blocked = True
            except Exception as error:
                turn["status"] = "failed"
                turn["error_type"] = type(error).__name__
                blocked = True
            if events:
                turn["turn_id"] = events[0].turn.turn_id
                turn["trace_id"] = events[0].turn.trace_id
            turn["latency"] = events.latency(adapter=self.adapter, audio=isinstance(item, AudioInput))
            turn["trace"] = events.report()
            llm_attempted = any(event.name == "llm.started" for event in events)
            usage = self.usage.pop(turn.get("turn_id"), None)
            turn["usage"] = usage_report(usage, attempted=llm_attempted, local=self.provider_mode == "local")
            if isinstance(item, AudioInput):
                if capture and capture.final is not None:
                    turn["transcript"] = capture.final.text
                    turn["transcript_language"] = capture.final.language
                elif turn["status"] == "no_speech":
                    turn["transcript"] = ""
                if turn["transcript"] is not None:
                    turn["transcript_metrics"] = transcript_metrics(item.reference_transcript, turn["transcript"])
                    user_message["observed_transcript"] = turn["transcript"]
                names = {event.name: event for event in events if event.name.startswith("vad.")}
                if "vad.endpoint" in names or turn["status"] == "no_speech":
                    endpoint = names.get("vad.endpoint")
                    turn["vad_metrics"] = vad_metrics(
                        item.audio.duration_seconds * 1000, item.speech_interval_ms,
                        start_ms=names["vad.speech_started"].audio_offset_ms if endpoint else None,
                        end_ms=names["vad.speech_ended"].audio_offset_ms if endpoint else None,
                        endpoint_ms=endpoint.audio_offset_ms if endpoint else None,
                        reason=endpoint.reason if endpoint else "track_end",
                    )
            history.append(user_message)
            # The current production runtime has no registered tools, action executor,
            # workflow engine or structured retrieval citations.
            evidence = Evidence(tools=(), actions=(), citations=())
            turn["evidence"] = {"tools": [], "actions": [], "citations": [], "workflow_state": None}
            turn["assertions"] = evaluate_assertions(
                case_turn.expected, status=turn["status"], reply=turn["reply"], evidence=evidence,
                prior_user_text=" ".join(prior_user_text),
            )
            if self.judge and turn["status"] == "completed" and turn["reply"]:
                turn["judge"] = await self.judge.score(judge_payload(case.language, history,
                                                                    case_turn.expected, turn["reply"]))
            turn["verdict"] = verdict(turn["assertions"], turn["judge"],
                                      semantic_required=case_turn.expected.outcome != "no_speech")
            if turn["reply"]:
                history.append({"role": "assistant", "content": turn["reply"]})
        return result

    async def run(self, dataset: Dataset, cases: list[EvalCase]) -> dict:
        started = datetime.now(timezone.utc).isoformat()
        results = [await self.run_case(dataset, case) for case in cases]
        turns = [turn for case in results for turn in case["turns"]]
        by_language = {
            language: aggregate_metrics([turn for case in results if case["language"] == language
                                         for turn in case["turns"]])
            for language in sorted({case["language"] for case in results})
        }
        by_tag = {
            tag: aggregate_metrics([turn for case in results if tag in case["tags"]
                                    for turn in case["turns"]])
            for tag in sorted({tag for case in results for tag in case["tags"]})
        }
        judged = [turn["judge"] for turn in turns if turn["judge"] is not None]
        runtime_usage = [turn["usage"] for turn in turns]
        judge_usage = [item["usage"] for item in judged]
        return {
            "schema_version": 1, "run_id": uuid4().hex, "started_at": started,
            "dataset_id": dataset.manifest.dataset_id, "version": dataset.manifest.version,
            "dataset_manifest_sha256": sha256_file(dataset.manifest_path),
            "system_prompt_sha256": hashlib.sha256(SYSTEM_PROMPT.encode()).hexdigest(),
            "models": {"stt": self.settings.stt_model if self.provider_mode == "local" else "scripted",
                       "stt_revision": getattr(self.stt, "model_revision", None),
                       "llm": self.settings.llm_model if self.provider_mode == "local" else "fake",
                       "llm_digest": getattr(self.llm, "model_digest", None),
                       "tts": [self.settings.tts_voice, self.settings.tts_hindi_voice]
                              if self.provider_mode == "local" else "tone"},
            "assertions": dict(Counter(turn["assertions"]["status"] for turn in turns)),
            "judge": {"mode": "local" if self.judge else "off",
                      "statuses": dict(Counter(item["status"] for item in judged)),
                      "calibrated_scores": sum(item["calibrated"] for item in judged)},
            "verdicts": dict(Counter(turn["verdict"] for turn in turns)),
            "latency": aggregate_latency([turn["latency"] for turn in turns if turn["latency"] is not None]),
            "usage": {"runtime": aggregate_usage(runtime_usage), "judge": aggregate_usage(judge_usage),
                      "total": aggregate_usage(runtime_usage + judge_usage)},
            "adapter": self.adapter, "providers": self.provider_mode,
            "transcript_quality_measured": self.provider_mode == "local" and any(
                turn["transcript_metrics"] is not None for turn in turns),
            "normalization": NORMALIZATION,
            "audio_timeline": "received_media" if self.adapter == "webrtc" else "source_pcm",
            "cases": len(results), "statuses": dict(Counter(turn["status"] for turn in turns)),
            "metrics": aggregate_metrics(turns), "by_language": by_language, "by_tag": by_tag, "items": results,
        }
