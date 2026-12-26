"""Opt-in local diagnostics. Never attach a request body, raw path or conversation to a signal."""

import asyncio
from contextlib import contextmanager
from json import dumps
from math import isfinite
import os
from queue import Empty, Full, Queue
import sys
from threading import Event as Stop, Thread
from time import perf_counter, time
from urllib.parse import urlsplit

from .contracts import Event

STAGES = {"stt.completed", "llm.completed", "tts.completed", "llm.first_token",
          "tts.first_audio", "turn.completed", "vad.endpoint"}
TERMINAL = {"turn.failed", "turn.completed", "turn.cancelled"}
EVENTS = STAGES | TERMINAL | {"turn.started", "playback.interrupted", "barge_in.detected",
                              "stt.failed", "llm.failed", "tts.failed", "media.failed",
                              "session.timeout", "session.disconnected", "session.limit"}
PROBES = {"/livez", "/healthz", "/readyz"}


def configured(service):
    endpoint = os.getenv("VOICE_OTLP_ENDPOINT", "")
    if not endpoint:
        return None
    if service not in {"business", "voice"}:
        raise ValueError("Unknown telemetry service")
    if endpoint == "http://collector:4318" and os.getenv("VOICE_COMPOSE_PROFILE") == "1":
        return Telemetry(service, endpoint)
    url = urlsplit(endpoint)
    if (url.scheme != "http" or url.hostname not in ("localhost", "127.0.0.1", "::1")
            or not url.port or url.username is not None or url.password is not None
            or url.path not in ("", "/") or url.query or url.fragment):
        raise ValueError("Use an explicit local OTLP HTTP origin")
    return Telemetry(service, endpoint.rstrip("/"))


class Telemetry:
    """Private SDK providers, bounded background export and newline-delimited JSON."""

    def __init__(self, service, endpoint):
        from opentelemetry.exporter.otlp.proto.http.metric_exporter import OTLPMetricExporter
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
        from opentelemetry.sdk.metrics import Histogram, MeterProvider
        from opentelemetry.sdk.metrics.export import PeriodicExportingMetricReader
        from opentelemetry.sdk.metrics.view import ExplicitBucketHistogramAggregation, View
        from opentelemetry.sdk.resources import Resource
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.export import BatchSpanProcessor
        from requests import Session

        def local_session():
            session = Session()
            session.trust_env = False
            session.max_redirects = 0
            return session

        self.service = service
        self.turns = {}
        self.messages = Queue(maxsize=1024)
        self.closed = Stop()
        self.thread = Thread(target=self._write, name="vr-json-log", daemon=True)
        resource = Resource({"service.name": "voiceresolve-" + service})
        self.traces = TracerProvider(resource=resource, shutdown_on_exit=False)
        self.traces.add_span_processor(BatchSpanProcessor(
            OTLPSpanExporter(endpoint + "/v1/traces", timeout=2, session=local_session()),
            max_queue_size=1024, max_export_batch_size=128, schedule_delay_millis=1000))
        self.tracer = self.traces.get_tracer("voiceresolve")
        reader = PeriodicExportingMetricReader(
            OTLPMetricExporter(endpoint + "/v1/metrics", timeout=2, session=local_session()),
            export_interval_millis=5000, export_timeout_millis=3000)
        buckets = (0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2, 3, 5, 8, 10, 15, 30, 60, 120)
        self.metrics = MeterProvider(resource=resource, metric_readers=[reader], shutdown_on_exit=False,
                                     views=[View(instrument_type=Histogram, instrument_name="vr_*_seconds",
                                                 aggregation=ExplicitBucketHistogramAggregation(buckets))])
        meter = self.metrics.get_meter("voiceresolve")
        self.requests = meter.create_counter("vr_http_requests")
        self.duration = meter.create_histogram("vr_http_duration_seconds")
        self.events = meter.create_counter("vr_voice_events")
        self.latency = meter.create_histogram("vr_voice_stage_seconds")
        self.dropped = meter.create_counter("vr_log_dropped")
        self.ready = meter.create_gauge("vr_ready")
        self.heartbeat = meter.create_gauge("vr_heartbeat_seconds")
        self.admissions = meter.create_counter("vr_voice_admission")
        self.calls = meter.create_gauge("vr_voice_active")
        self.capacity = meter.create_gauge("vr_voice_capacity")
        self.draining = meter.create_gauge("vr_voice_draining")
        self.thread.start()

    def _write(self):
        while not self.closed.is_set() or not self.messages.empty():
            try:
                record = self.messages.get(timeout=0.2)
            except Empty:
                continue
            try:
                print(dumps(record, allow_nan=False), file=sys.stderr, flush=True)
            except (OSError, ValueError):
                self.dropped.add(1, {"service": self.service})

    def _log(self, event, span, **fields):
        context = span.get_span_context()
        try:
            self.messages.put_nowait({"timestamp": time(), "service": self.service, "event": event,
                                       "trace_id": f"{context.trace_id:032x}", "span_id": f"{context.span_id:016x}",
                                       **fields})
        except Full:
            self.dropped.add(1, {"service": self.service})

    @contextmanager
    def request(self, method, route):
        from opentelemetry.trace import SpanKind, StatusCode

        method = method if method in {"GET", "HEAD", "POST", "PUT", "DELETE", "PATCH", "OPTIONS"} else "OTHER"
        labels = {"service": self.service, "method": method}
        started = perf_counter()
        status = 500
        with self.tracer.start_as_current_span("http.request", kind=SpanKind.SERVER,
                                               record_exception=False, set_status_on_exception=False) as span:
            try:
                result = {"status": 500, "trace_id": f"{span.get_span_context().trace_id:032x}"}
                yield result
                status = result["status"]
            except asyncio.CancelledError:
                status = 499
                raise
            finally:
                template = route() or "unmatched"
                elapsed = perf_counter() - started
                labels.update(route=template, status=str(status))
                span.update_name(f"{method} {template}")
                span.set_attributes({"http.route": template, "http.request.method": method,
                                     "http.response.status_code": status})
                if status >= 500:
                    span.set_status(StatusCode.ERROR)
                self.requests.add(1, labels)
                self.duration.record(elapsed, labels)
                self._log("http.request", span, method=method, route=template, status=status,
                          duration_ms=round(elapsed * 1000, 2))

    def probe(self, path, status):
        labels = {"service": self.service}
        self.heartbeat.set(time(), labels)
        if path == "/readyz":
            self.ready.set(int(status == 200), labels)

    def admission(self, outcome, active, limit, draining):
        labels = {"service": self.service}
        self.calls.set(active, labels)
        self.capacity.set(limit, labels)
        self.draining.set(int(draining), labels)
        if outcome in {"capacity", "draining", "admitted", "released", "drained", "drain_started"}:
            self.admissions.add(1, {**labels, "outcome": outcome})
            span = self.tracer.start_span("voice.admission")
            span.set_attribute("outcome", outcome)
            self._log("voice.admission", span, outcome=outcome, active=active, limit=limit)
            span.end()

    def voice(self, event: Event):
        """Only fixed event names and finite timings cross the telemetry boundary."""
        from opentelemetry.trace import StatusCode

        name = event.name
        if name not in EVENTS or self.closed.is_set():
            return
        labels = {"service": self.service, "event": name}
        self.events.add(1, labels)
        key = event.turn.turn_id
        if name == "turn.started" and key not in self.turns:
            if len(self.turns) >= 128:
                stale = self.turns.pop(next(iter(self.turns)))
                stale.end()
            self.turns[key] = self.tracer.start_span("voice.turn")
        span = self.turns.get(key)
        standalone = span is None
        if standalone:
            span = self.tracer.start_span(name)
        elapsed = event.elapsed_ms
        fields = {}
        if name in STAGES and elapsed is not None and isfinite(elapsed) and elapsed >= 0:
            self.latency.record(elapsed / 1000, {"service": self.service, "stage": name})
            fields["elapsed_ms"] = round(elapsed, 2)
        span.add_event(name, fields)
        if name.endswith(".failed"):
            span.set_status(StatusCode.ERROR)
        self._log(name, span, **fields)
        if name in TERMINAL or standalone:
            self.turns.pop(key, None)
            span.set_attribute("outcome", name)
            span.end()

    def close(self):
        if self.closed.is_set():
            return
        self.closed.set()
        for span in self.turns.values():
            span.end()
        self.turns.clear()
        self.metrics.shutdown(timeout_millis=4000)
        self.traces.shutdown()
        self.thread.join(timeout=1)


class BusinessTelemetry:
    """Observe the full ASGI response, including the investigation stream."""

    def __init__(self, app, telemetry):
        self.app = app
        self.telemetry = telemetry

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        path = scope["path"]
        if path in PROBES:
            async def probe(message):
                if message["type"] == "http.response.start":
                    self.telemetry.probe(path, message["status"])
                await send(message)
            return await self.app(scope, receive, probe)

        def route():
            return getattr(scope.get("route"), "path", None)

        with self.telemetry.request(scope["method"], route) as result:
            async def respond(message):
                if message["type"] == "http.response.start":
                    result["status"] = message["status"]
                    message.setdefault("headers", []).append((b"x-trace-id", result["trace_id"].encode()))
                await send(message)
            await self.app(scope, receive, respond)
