"""Versioned, tenant-authenticated entry points for native voice clients."""

import asyncio
from dataclasses import asdict
import re

from aiohttp import web
import psycopg

from ..business.service import BusinessError
from .mobile_history import MODES, MobileCallJournal, get_history, list_history
from .rooms import join_token


def register_routes(app, manager, live, service):
    async def authenticate(request):
        scheme, _, token = request.headers.get("Authorization", "").partition(" ")
        if scheme.lower() != "bearer" or not token:
            raise web.HTTPUnauthorized()

        def resolve():
            with service.authenticated(request.match_info["tenant_id"], token) as repo:
                return repo.actor

        try:
            return await asyncio.to_thread(resolve), token
        except BusinessError:
            raise web.HTTPUnauthorized() from None
        except (psycopg.Error, ValueError):
            raise web.HTTPServiceUnavailable(text="Authentication unavailable") from None

    async def database_call(operation, *args):
        try:
            return await asyncio.to_thread(operation, service.database, *args)
        except (psycopg.Error, ValueError):
            raise web.HTTPServiceUnavailable(text="Call history unavailable") from None

    async def owned_session(request):
        actor, _ = await authenticate(request)
        session_id = request.match_info["session"]
        if not re.fullmatch(r"[a-f0-9]{32}", session_id):
            raise web.HTTPNotFound()
        session = manager.sessions.get(session_id)
        if session is not None:
            if (session.scope.tenant_id != actor.tenant_id or session.principal_id != actor.principal_id
                    or session.journal is None):
                raise web.HTTPNotFound()
            return session, None
        archived = await database_call(get_history, actor, session_id)
        if archived is None:
            raise web.HTTPNotFound()
        return None, archived

    def snapshot(session):
        return session.journal.snapshot(session.scope.session_id, session.state, session.reason, session.sequence)

    async def me(request):
        actor, _ = await authenticate(request)
        return web.json_response(asdict(actor))

    async def start(request):
        actor, token = await authenticate(request)
        if request.content_type != "application/json":
            raise web.HTTPUnsupportedMediaType()
        try:
            body = await request.json()
        except ValueError:
            raise web.HTTPBadRequest(text="Invalid session request") from None
        if not isinstance(body, dict) or not isinstance(body.get("mode", "conversation"), str):
            raise web.HTTPBadRequest(text="Invalid session request")
        mode = body.get("mode", "conversation")
        if mode not in MODES:
            raise web.HTTPBadRequest(text="Invalid voice mode")
        # Client identity claims are ignored; the authenticated actor determines both room and workflow.
        journal = MobileCallJournal(service.database, actor, mode, manager.settings.live_max_utterances)
        llm = None
        if mode == "business":
            from ..business.tools import BusinessTools
            from ..business.specialists import SpecialistWorkflow
            from ..business.workflow import BusinessAgent
            tools = BusinessTools(service, actor.tenant_id, token, expected_principal=actor.principal_id)
            llm = BusinessAgent(SpecialistWorkflow.from_settings(tools, manager.settings))
        session = await manager.start(tenant_id=actor.tenant_id, principal_id=actor.principal_id,
                                      journal=journal, llm=llm)
        try:
            participant_token = join_token(live, session.scope, "user", ttl=120)
        except BaseException:
            await manager.stop(session)
            raise
        return web.json_response({
            "session_id": session.scope.session_id,
            "room": session.scope.name,
            "url": live.url,
            "token": participant_token,
            "mode": mode,
        }, status=201)

    async def history(request):
        actor, _ = await authenticate(request)
        try:
            limit, offset = int(request.query.get("limit", 50)), int(request.query.get("offset", 0))
            if not 1 <= limit <= 50 or not 0 <= offset <= 100000:
                raise ValueError
        except ValueError:
            raise web.HTTPBadRequest(text="Invalid pagination") from None
        return web.json_response({"items": await database_call(list_history, actor, limit, offset)})

    async def status(request):
        session, archived = await owned_session(request)
        return web.json_response(snapshot(session) if session is not None else archived)

    async def stop(request):
        session, archived = await owned_session(request)
        if session is None:
            return web.json_response(archived)
        await manager.stop(session)
        return web.json_response(snapshot(session))

    async def admin_live(request):
        actor, _ = await authenticate(request)
        if actor.role != "tenant_admin":
            raise web.HTTPForbidden()
        manager._prune()
        active, recent = [], []
        for session in manager.sessions.values():
            if session.scope.tenant_id != actor.tenant_id or session.journal is None:
                continue
            journal = session.journal
            entry = {"session_id": session.scope.session_id, "principal_id": session.principal_id,
                     "mode": journal.mode, "state": session.state,
                     "activity": journal.activity if session.state in {"connecting", "active"} else "ended",
                     "started_at": journal.started_at.isoformat(),
                     "ended_at": journal.ended_at.isoformat() if journal.ended_at else None}
            (active if session.state in {"connecting", "active"} else recent).append(entry)
        return web.json_response({"active": sorted(active, key=lambda item: item["started_at"], reverse=True),
                                  "recent": sorted(recent, key=lambda item: item["started_at"], reverse=True),
                                  "active_count": len(active)})

    prefix = "/v1/tenants/{tenant_id}"
    app.router.add_get(prefix + "/me", me)
    app.router.add_get(prefix + "/admin/voice/live", admin_live)
    app.router.add_post(prefix + "/voice/sessions", start)
    app.router.add_get(prefix + "/voice/sessions", history)
    app.router.add_get(prefix + "/voice/sessions/{session}", status)
    app.router.add_delete(prefix + "/voice/sessions/{session}", stop)
