"""Correlated event traces, critical-path latency and locally billed usage."""

from dataclasses import asdict
from math import ceil
from time import perf_counter
from typing import Callable

from ..privacy import sanitized
from ..contracts import Event
from ..providers.ollama import OllamaUsage


class TurnTrace:
    def __init__(self, clock: Callable[[], float] = perf_counter):
        self.clock = clock
        self.started = clock()
        self.events: list[Event] = []
        self.records: list[dict] = []
        self.probe_first_audio_ms: float | None = None

    def offset_ms(self) -> float:
        return (self.clock() - self.started) * 1000

    def append(self, event: Event) -> None:
        self.events.append(event)
        self.records.append({"sequence": len(self.events), "offset_ms": self.offset_ms(), **sanitized(asdict(event))})

    def extend(self, events) -> None:
        for event in events:
            self.append(event)

    def __iter__(self):
        return iter(self.events)

    def __bool__(self):
        return bool(self.events)

    def __getitem__(self, index):
        return self.events[index]

    def on_probe_first_audio(self) -> None:
        if self.probe_first_audio_ms is None:
            self.probe_first_audio_ms = self.offset_ms()

    def latency(self, *, adapter: str, audio: bool) -> dict:
        first = {}
        for event in self.records:
            first.setdefault(event["name"], event)

        def elapsed(name):
            event = first.get(name)
            return event["elapsed_ms"] if event else None

        def offset(name):
            event = first.get(name)
            return event["offset_ms"] if event else None

        def delta(end, start):
            return end - start if end is not None and start is not None and end >= start else None

        endpoint = offset("vad.endpoint")
        first_audio = offset("tts.first_audio")
        if first_audio is None and audio and adapter == "offline":
            first_audio = offset("tts.completed")
        source = offset("playback.first_frame")
        filler = offset("filler.completed")
        kind = None
        if source is not None:
            if filler is not None and filler >= source:
                kind = "filler"
            elif offset("filler.started") is not None and offset("filler.skipped") is None and filler is None:
                kind = "unknown"
            else:
                kind = "reply"
        return {
            "wall_ms": self.offset_ms(),
            "stt_ms": elapsed("stt.completed"),
            "llm_ms": elapsed("llm.completed"),
            "tts_ms": elapsed("tts.completed"),
            "runtime_turn_ms": elapsed("turn.completed"),
            "llm_first_token_ms": elapsed("llm.first_token"),
            "tts_first_audio_ms": elapsed("tts.first_audio"),
            "endpoint_hangover_ms": elapsed("vad.endpoint"),
            "endpoint_to_synthesized_audio_ms": delta(first_audio, endpoint),
            "endpoint_to_source_frame_ms": delta(source, endpoint),
            "endpoint_to_probe_audio_ms": delta(self.probe_first_audio_ms, endpoint),
            "source_first_frame_kind": kind,
            "audible_ttfa_ms": None,
        }

    def report(self) -> dict:
        return {"schema_version": 1, "clock": "monotonic_ms_from_replay_turn_start",
                "events": self.records, "probe_first_audio_offset_ms": self.probe_first_audio_ms}


def usage_report(usage: OllamaUsage | None, *, attempted: bool, local: bool) -> dict:
    return {
        "model": usage.model if usage else None,
        "model_digest": usage.model_digest if usage else None,
        "llm_attempted": attempted,
        "prompt_tokens": usage.prompt_tokens if usage else None,
        "completion_tokens": usage.completion_tokens if usage else None,
        "external_cost_usd": 0.0,  # Only loopback, installed local providers are enabled.
        "local_compute_cost_usd": None,
        "billing": "local_unmetered" if local else "fake",
    }


def aggregate_usage(items: list[dict]) -> dict:
    summary = {"calls_attempted": sum(item["llm_attempted"] for item in items),
               "external_cost_usd": sum(item["external_cost_usd"] for item in items),
               "local_compute_cost_usd": None}
    for key in ("prompt_tokens", "completion_tokens"):
        values = [item[key] for item in items if item[key] is not None]
        summary[key] = sum(values) if values else None
        summary[f"{key}_samples"] = len(values)
    return summary


def aggregate_latency(items: list[dict]) -> dict:
    result = {}
    keys = sorted({key for item in items for key in item if key.endswith("_ms")})
    for key in keys:
        values = sorted(item[key] for item in items if item.get(key) is not None)
        result[key] = {"samples": len(values),
                       "p50": values[ceil(len(values) * .50) - 1] if values else None,
                       "p95": values[ceil(len(values) * .95) - 1] if values else None}
    return result
