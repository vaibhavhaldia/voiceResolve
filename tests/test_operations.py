"""Readiness failures and actual wire-level observability contracts."""

import asyncio
from contextlib import contextmanager
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from test_business_api import pg

from voiceresolve.business.api import create_app
from voiceresolve.config import Settings
from voiceresolve.contracts import Turn, Transcript, Event
from voiceresolve.observability import configured


class DatabaseProbe:
    unavailable = False

    def check(self):
        if self.unavailable:
            raise RuntimeError("sensitive dependency details")


def test_business_degraded_and_recovered(monkeypatch):
    monkeypatch.delenv("VOICE_OTLP_ENDPOINT", raising=False)
    db = DatabaseProbe()
    with TestClient(create_app(db)) as client:
        assert client.get("/readyz").json() == {"status": "ready"}
        assert client.get("/healthz").json() == {"status": "ok"}
        db.unavailable = True
        assert client.get("/livez").status_code == 200
        for path in ("/readyz", "/healthz"):
            response = client.get(path)
            assert response.status_code == 503
            assert response.json() == {"status": "unavailable"}
        db.unavailable = False
        assert client.get("/readyz").status_code == 200


def test_voice_room_and_database_checks(tmp_path, monkeypatch):
    pytest.importorskip("livekit.api")
    from livekit import api
    from aiohttp.test_utils import TestClient as Client, TestServer
    from voiceresolve.live.rooms import LiveSettings
    from voiceresolve.live.web import create_app as gateway

    class LiveKit:
        unavailable = False

        def __init__(self, *args, **kwargs):
            self.room = self

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def list_rooms(self, request):
            if self.unavailable:
                raise TimeoutError("private room detail")

    async def run():
        db = DatabaseProbe()
        live = LiveSettings("ws://127.0.0.1:7880", "test", "secret" * 8)
        app = gateway(Settings(), live, tmp_path, lambda event: None, mobile_service=SimpleNamespace(database=db))
        async with Client(TestServer(app, host="127.0.0.1")) as client:
            assert (await client.get("/readyz")).status == 200
            LiveKit.unavailable = True
            assert (await client.get("/healthz")).status == 200
            assert (await client.get("/readyz")).status == 503
            LiveKit.unavailable = False
            db.unavailable = True
            assert (await (await client.get("/readyz")).json()) == {"status": "unavailable"}
            db.unavailable = False
            assert (await client.get("/readyz")).status == 200

    monkeypatch.delenv("VOICE_OTLP_ENDPOINT", raising=False)
    monkeypatch.setattr(api, "LiveKitAPI", LiveKit)
    asyncio.run(run())


@pytest.mark.parametrize("url", ["https://example.org:4318", "http://collector:4318", "http://127.0.0.1:4318/other",
                                 "http://a:b@localhost:4318", "http://127.0.0.1:4318?credential=secret"])
def test_diagnostics_restrict_targets(monkeypatch, url):
    monkeypatch.delenv("VOICE_COMPOSE_PROFILE", raising=False)
    monkeypatch.setenv("VOICE_OTLP_ENDPOINT", url)
    with pytest.raises(ValueError):
        configured("business")


@contextmanager
def sink(monkeypatch):
    payloads = []

    class Receiver(BaseHTTPRequestHandler):
        def do_POST(self):
            payloads.append((self.path, self.rfile.read(int(self.headers["Content-Length"]))))
            self.send_response(200)
            self.end_headers()

        def log_message(self, *args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Receiver) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        monkeypatch.setenv("VOICE_OTLP_ENDPOINT", f"http://127.0.0.1:{server.server_port}")
        try:
            yield payloads
        finally:
            server.shutdown()
            thread.join()


def test_exported_request_and_turn_signals_are_scoped(monkeypatch, capsys):
    pytest.importorskip("opentelemetry.sdk")
    from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest
    from opentelemetry.proto.collector.metrics.v1.metrics_service_pb2 import ExportMetricsServiceRequest

    with sink(monkeypatch) as payloads:
        with TestClient(create_app(DatabaseProbe())) as client:
            assert client.get("/readyz").status_code == 200
            response = client.get("/v1/tenants/private-tenant/me?key=private-query",
                                  headers={"Authorization": "Basic private-credential"})
            assert response.status_code == 401
            assert "x-trace-id" in response.headers
            assert client.get("/secret-other-path").status_code == 404
        voice = configured("voice")
        turn = Turn("private-tenant", "private-session")
        try:
            voice.voice(Event(turn, "turn.started"))
            voice.voice(Event(turn, "stt.completed", 120, transcript=Transcript("private-speech", "en")))
            voice.voice(Event(turn, "turn.failed", 420, error_type="private-exception"))
            assert not voice.turns
        finally:
            voice.close()
    logs = [json.loads(line) for line in capsys.readouterr().err.splitlines() if line.startswith("{")]
    spans = [span for path, raw in payloads if path == "/v1/traces"
             for resource in ExportTraceServiceRequest.FromString(raw).resource_spans
             for scope in resource.scope_spans for span in scope.spans]
    metrics = {metric.name: metric for path, raw in payloads if path == "/v1/metrics"
               for resource in ExportMetricsServiceRequest.FromString(raw).resource_metrics
               for scope in resource.scope_metrics for metric in scope.metrics}
    assert any(span.name == "GET /v1/tenants/{tenant_id}/me"
               and span.trace_id.hex() == response.headers["x-trace-id"] for span in spans)
    assert metrics["vr_heartbeat_seconds"].HasField("gauge")
    assert metrics["vr_ready"].gauge.data_points[0].as_int == 1
    assert metrics["vr_http_duration_seconds"].HasField("histogram")
    assert any(point.sum == pytest.approx(0.12) for point in metrics["vr_voice_stage_seconds"].histogram.data_points)
    turn_span = next(span for span in spans if span.name == "voice.turn")
    assert turn_span.status.code == 2
    assert {e.name for e in turn_span.events} == {"turn.started", "stt.completed", "turn.failed"}
    assert any(item["trace_id"] == turn_span.trace_id.hex() and item["event"] == "turn.failed" for item in logs)
    assert "private-" not in str((logs, spans, metrics))
    assert "secret-other-path" not in str((logs, spans, metrics))


def test_secret_generation_reruns_and_build_context(tmp_path):
    from pathlib import Path
    import runpy

    root = Path(__file__).resolve().parents[1]
    setup = runpy.run_path(str(root / "scripts/compose_setup.py"))
    directory = tmp_path / "private"
    setup["initialize"](directory)
    generated = {item.name: item.read_bytes() for item in directory.iterdir()}
    assert set(generated) == {"postgres", "vault", "runtime", "grafana"}
    assert len(set(generated.values())) == 4
    setup["initialize"](directory)
    assert all(path.read_bytes() == generated[path.name] for path in directory.iterdir())
    (directory / "runtime").chmod(0o644)
    with pytest.raises(ValueError, match="private"):
        setup["initialize"](directory)
    assert (root / ".dockerignore").read_text().startswith("**\n")
    assert "!output" not in (root / ".dockerignore").read_text()



def test_compose_restricted_role_upgrade(pg, monkeypatch):
    from pathlib import Path
    import runpy
    from secrets import token_urlsafe

    runtime = runpy.run_path(str(Path(__file__).resolve().parents[1] / "deploy/runtime.py"))
    main = runtime["main"]
    password = token_urlsafe(32)
    monkeypatch.setitem(main.__globals__, "secret", lambda name: password)
    admin, app, _tokens = pg
    monkeypatch.setitem(main.__globals__, "dsn", lambda user, value: admin if user == "postgres" else app)
    main("migrate")
    main("migrate")
    with TestClient(create_app(runtime["Database"](app))) as client:
        assert client.get("/readyz").status_code == 200
    monkeypatch.setenv("LOCAL_ONLY", "false")
    with pytest.raises(ValueError):
        main("migrate")
