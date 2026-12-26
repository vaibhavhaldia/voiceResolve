"""Loopback browser gateway, scoped session provisioning, and worker lifecycle."""

import asyncio
from collections import deque
from dataclasses import asdict, dataclass, field, replace
import hmac
from pathlib import Path
import secrets
import signal
from time import monotonic
from uuid import uuid4

from aiohttp import web

from ..config import Settings
from ..contracts import Event, VoiceReply
from ..prompts import SYSTEM_PROMPT
from ..privacy import redact
from .rooms import LiveSettings, RoomScope, create_room, delete_room, join_token
from .transport import run_worker
from .worker import VoiceWorker


@dataclass
class BrowserSession:
    scope: RoomScope
    capability: str = field(default_factory=lambda: secrets.token_urlsafe(32), repr=False)
    ready: asyncio.Event = field(default_factory=asyncio.Event)
    state: str = "connecting"
    reason: str | None = None
    events: deque[dict] = field(default_factory=lambda: deque(maxlen=256))
    sequence: int = 0
    task: asyncio.Task | None = None
    ended_at: float | None = None
    stop_requested: bool = False
    principal_id: str | None = None
    journal: object | None = field(default=None, repr=False)

    def append(self, event: dict) -> None:
        self.sequence += 1
        self.events.append({"sequence": self.sequence, **event})
        if self.journal is not None:
            self.journal.observe(event)


class BrowserSessions:
    def __init__(self, settings: Settings, live: LiveSettings, emit, *, system=SYSTEM_PROMPT,
                 room_creator=create_room, room_deleter=delete_room, worker_runner=run_worker):
        self.settings = settings
        self.live = live
        self.emit = emit
        self.system = system
        self.room_creator = room_creator
        self.room_deleter = room_deleter
        self.worker_runner = worker_runner
        self.draining = False
        self.refusals = {"capacity": 0, "draining": 0}
        self.peak_sessions = 0
        self._drain_task = None
        self._monitor = None
        self._stt = None
        self.sessions: dict[str, BrowserSession] = {}

    @property
    def active_count(self):
        # Connecting and cleaning up rooms still hold a reservation.
        return sum(session.ended_at is None for session in self.sessions.values())

    def report(self, outcome):
        if self._monitor:
            self._monitor.admission(outcome, self.active_count, self.settings.max_concurrent_sessions,
                                    self.draining)

    def require_capacity(self):
        reason = "draining" if self.draining else "capacity"
        if self.draining or self.active_count >= self.settings.max_concurrent_sessions:
            self.refusals[reason] += 1
            self.report(reason)
            message = "Voice gateway is draining" if self.draining else "Maximum concurrent voice sessions reached"
            raise web.HTTPServiceUnavailable(text=message, headers={"Retry-After": "5"})

    def begin_drain(self):
        """Freeze admission before yielding. Multiple shutdown paths share one deadline."""
        if self._drain_task is None:
            self.draining = True
            self.report("drain_started")
            self._drain_task = asyncio.create_task(self._finish_drain())
        return self._drain_task

    async def _finish_drain(self):
        calls = [s for s in self.sessions.values() if s.task is not None and not s.task.done()]
        if calls:
            _, pending = await asyncio.wait([s.task for s in calls], timeout=self.settings.live_drain_seconds)
            await asyncio.gather(*(self.stop(s) for s in calls if s.task in pending))
        self.report("drained")

    async def drain(self):
        await asyncio.shield(self.begin_drain())

    def _prune(self) -> None:
        ended = [s for s in self.sessions.values() if s.ended_at is not None]
        for session in ended:
            if monotonic() - session.ended_at > 300:
                self.sessions.pop(session.scope.session_id, None)
        for session in ended[:-32]:
            self.sessions.pop(session.scope.session_id, None)

    async def start(self, *, tenant_id: str = "local-development",
                    principal_id: str | None = None, journal=None, llm=None) -> BrowserSession:
        self._prune()
        self.require_capacity()
        scope = RoomScope(tenant_id, uuid4().hex)
        session = BrowserSession(scope, principal_id=principal_id, journal=journal)
        self.sessions[scope.session_id] = session
        self.peak_sessions = max(self.peak_sessions, self.active_count)
        self.report("admitted")

        def event(event: Event) -> None:
            projected = asdict(event)
            if event.transcript:
                projected["transcript"]["text"] = redact(event.transcript.text)
            session.append(projected)
            self.emit(replace(event, transcript=None) if principal_id is not None else event)

        def ready() -> None:
            session.state = "active"
            session.ready.set()

        def reply(result: VoiceReply) -> None:
            entry = {"name": "reply.completed", "turn": asdict(result.turn), "text": redact(result.text)}
            evidence = getattr(llm, "last_result", None)
            if evidence and evidence.get("request_id") == result.turn.turn_id:
                record = evidence.get("record") or {}
                entry["business"] = {"status": evidence["status"], "intent": evidence.get("intent"),
                                     "reference": record.get(f"{evidence.get('intent')}_id"),
                                     "record_status": record.get("status")}
            session.append(entry)

        async def execute():
            try:
                async with asyncio.timeout(self.settings.timeout_seconds):
                    await self.room_creator(self.live, scope)
                from ..providers.whisper import WhisperSTT
                from ..providers.ollama import OllamaLLM
                from ..providers.platform import PlatformTTS
                # Whisper serializes native inference and waits for cancelled work to drain.
                # Share its model, while the conversation, credentials and reply queue stay room-local.
                if self._stt is None:
                    self._stt = WhisperSTT(self.settings)
                worker = VoiceWorker(self.settings, scope, self._stt,
                                     llm if llm is not None else OllamaLLM(self.settings), PlatformTTS(self.settings),
                                     event, self.system)
                await self.worker_runner(self.live, scope, worker, ready, continuous=True, on_reply=reply)
                session.state = "ended"
                session.reason = "Session limit reached"
            except asyncio.CancelledError:
                session.state = "ended"
                session.reason = "Call ended"
                raise
            except TimeoutError:
                session.state = "ended"
                session.reason = "Voice session timed out"
            except Exception as error:
                if "disconnected" in str(error):
                    session.state = "ended"
                    session.reason = "Call disconnected"
                else:
                    session.state = "error"
                    session.reason = f"Voice session failed ({type(error).__name__})"
            finally:
                # The scope is generated by this gateway; deletion cannot affect another room.
                try:
                    async with asyncio.timeout(min(5, self.settings.timeout_seconds)):
                        await self.room_deleter(self.live, scope)
                except Exception:
                    pass
                if journal is not None:
                    try:
                        async with asyncio.timeout(self.settings.timeout_seconds):
                            await asyncio.to_thread(journal.save, scope.session_id, session.state,
                                                    session.reason, session.sequence)
                    except Exception:
                        # The media room has already been released. Report storage failure to the owner.
                        journal.saved = False
                session.ended_at = monotonic()
                self.report("released")

        session.task = asyncio.create_task(execute())

        def release_unstarted(task):
            # A cancelled task can finish before its coroutine has entered the try/finally.
            if task.cancelled() and session.ended_at is None:
                session.state, session.reason = "ended", "Call ended"
                session.ended_at = monotonic()
                self.report("released")

        session.task.add_done_callback(release_unstarted)
        waiting = asyncio.create_task(session.ready.wait())
        try:
            done, _ = await asyncio.wait((waiting, session.task),
                                         timeout=self.settings.timeout_seconds,
                                         return_when=asyncio.FIRST_COMPLETED)
            if waiting not in done or not session.ready.is_set() or session.state != "active":
                await self.stop(session)
                raise web.HTTPServiceUnavailable(text=session.reason or "Voice worker could not start")
            return session
        except BaseException:
            await self.stop(session)
            raise
        finally:
            waiting.cancel()
            await asyncio.gather(waiting, return_exceptions=True)

    async def stop(self, session: BrowserSession) -> None:
        if session.task is not None and not session.task.done():
            if not session.stop_requested and session.state in {"connecting", "active"}:
                session.stop_requested = True
                session.task.cancel()
            await asyncio.gather(session.task, return_exceptions=True)

    def authorize(self, request: web.Request) -> BrowserSession:
        session = self.sessions.get(request.match_info["session"])
        expected = f"Bearer {session.capability}" if session is not None else ""
        if (session is None or session.principal_id is not None
                or not hmac.compare_digest(request.headers.get("Authorization", ""), expected)):
            raise web.HTTPNotFound()
        return session

    async def close(self) -> None:
        self.draining = True
        await asyncio.gather(*(self.stop(session) for session in list(self.sessions.values())))


def create_app(settings: Settings, live: LiveSettings, static_root: Path, emit, *,
               system=SYSTEM_PROMPT, sessions: BrowserSessions | None = None,
               mobile_service=None, drain_signal=False) -> web.Application:
    settings.validate_local_policy()
    from ..observability import configured, PROBES
    telemetry = configured("voice")
    manager = sessions or BrowserSessions(settings, live, telemetry.voice if telemetry else emit, system=system)
    manager._monitor = telemetry
    manager.report("started")
    sdk = static_root / "node_modules/livekit-client/dist/livekit-client.umd.js"
    assets = {"index.html": static_root / "index.html", "app.js": static_root / "app.js",
              "styles.css": static_root / "styles.css", "state.js": static_root / "state.js",
              "livekit.js": sdk}

    @web.middleware
    async def local_only(request, handler):
        # Host validation protects loopback APIs against DNS rebinding.
        if request.host.split(":")[0] not in {"127.0.0.1", "localhost"}:
            raise web.HTTPForbidden(text="Local browser access only")
        if request.method in {"POST", "DELETE"}:
            origin = request.headers.get("Origin")
            if origin is not None and origin != f"http://{request.host}":
                raise web.HTTPForbidden(text="Cross-origin request rejected")
        response = await handler(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        return response

    @web.middleware
    async def observe(request, handler):
        template = request.match_info.route.resource
        path = template.canonical if template else "unmatched"
        if path in PROBES:
            response = await handler(request)
            telemetry.probe(path, response.status)
            return response
        with telemetry.request(request.method, lambda: path) as result:
            try:
                response = await handler(request)
                result["status"] = response.status
                response.headers["X-Trace-ID"] = result["trace_id"]
                return response
            except web.HTTPException as error:
                result["status"] = error.status
                error.headers["X-Trace-ID"] = result["trace_id"]
                raise

    middlewares = [local_only, observe] if telemetry else [local_only]
    app = web.Application(middlewares=middlewares, client_max_size=4096)

    async def index(_request):
        return web.FileResponse(assets["index.html"])

    async def static(request):
        path = assets.get(request.match_info["asset"])
        if path is None or not path.is_file():
            raise web.HTTPNotFound()
        return web.FileResponse(path)

    async def start(request):
        if request.content_type != "application/json":
            raise web.HTTPUnsupportedMediaType()
        session = await manager.start()
        try:
            token = join_token(live, session.scope, "user", ttl=120)
        except BaseException:
            await manager.stop(session)
            raise
        return web.json_response({
            "session_id": session.scope.session_id,
            "room": session.scope.name,
            "url": live.url,
            "token": token,
            "capability": session.capability,
        }, status=201)

    async def status(request):
        session = manager.authorize(request)
        try:
            since = max(0, int(request.query.get("since", "0")))
        except ValueError:
            raise web.HTTPBadRequest(text="Invalid event cursor") from None
        return web.json_response({
            "state": session.state, "reason": session.reason,
            "events": [event for event in session.events if event["sequence"] > since],
            "sequence": session.sequence,
        })

    async def stop(request):
        session = manager.authorize(request)
        await manager.stop(session)
        return web.json_response({"state": session.state})

    async def cleanup(_app):
        try:
            await manager.close()
        finally:
            if telemetry:
                await asyncio.to_thread(telemetry.close)

    async def health(_request):
        return web.json_response({"status": "ok"})

    async def ready(_request):
        if manager.draining:
            return web.json_response({"status": "draining"}, status=503)
        from livekit import api
        try:
            async with asyncio.timeout(4):
                if mobile_service is not None:
                    await asyncio.to_thread(mobile_service.database.check)
                async with api.LiveKitAPI(live.url, live.api_key, live.api_secret, failover=False) as client:
                    await client.room.list_rooms(api.ListRoomsRequest())
        except Exception:
            return web.json_response({"status": "unavailable"}, status=503)
        if manager.draining:
            return web.json_response({"status": "draining"}, status=503)
        return web.json_response({"status": "ready"})

    app.router.add_get("/healthz", health)
    app.router.add_get("/readyz", ready)
    app.router.add_get("/", index)
    app.router.add_get("/assets/{asset}", static)
    app.router.add_post("/api/session", start)
    app.router.add_get("/api/session/{session}", status)
    app.router.add_delete("/api/session/{session}", stop)
    if mobile_service is not None:
        from .mobile import register_routes
        register_routes(app, manager, live, mobile_service)
    async def shutdown(_app):
        await manager.drain()

    if drain_signal and hasattr(signal, "SIGUSR1"):
        async def install(_app):
            loop = asyncio.get_running_loop()
            loop.add_signal_handler(signal.SIGUSR1, manager.begin_drain)
            try:
                yield
            finally:
                loop.remove_signal_handler(signal.SIGUSR1)
        app.cleanup_ctx.append(install)
    app.on_shutdown.append(shutdown)
    app.on_cleanup.append(cleanup)
    return app


def serve(settings: Settings, live: LiveSettings, static_root: Path, port: int, emit, system: str,
          *, mobile: bool = False) -> None:
    if not 1 <= port <= 65535:
        raise ValueError("Browser port must be between 1 and 65535")
    if not (static_root / "node_modules/livekit-client/dist/livekit-client.umd.js").is_file():
        raise RuntimeError("Install browser dependencies with npm ci --prefix web")
    mobile_service = None
    if mobile:
        from ..business.database import Database
        from ..business.service import BusinessService
        database = Database.from_env()
        database.check()
        mobile_service = BusinessService(database)
    web.run_app(create_app(settings, live, static_root, emit, system=system, mobile_service=mobile_service, drain_signal=True),
                host="127.0.0.1", port=port, access_log=None)
