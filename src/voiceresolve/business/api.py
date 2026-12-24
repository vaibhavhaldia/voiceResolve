"""Versioned local business HTTP API. All operations authenticate at the repository boundary."""

import asyncio
from contextlib import asynccontextmanager
from dataclasses import asdict
from typing import Annotated, Literal

from fastapi import Depends, FastAPI, Header, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
import psycopg

from ..observability import BusinessTelemetry, configured
from .database import Database
from .service import BusinessError, BusinessService, ScopedRepository
from .requests import (TicketRequest, PolicyRequest, TenantSettingsRequest, OperationPolicyRequest, WhatsAppConsentRequest,
                       WhatsAppQueueRequest, BillableQuoteRequest, BillableDecisionRequest,
                       ByokRequest, InvestigationRequest)
from .policies.embedding import EmbeddingError, OllamaEmbedder
from .policies.retrieval import retrieve
from .provider_access import MeteredEmbedder, ProviderGate, usage_report



def create_app(database: Database, *, policy_embedder=None, webhook_keys=None, callback_routes=None) -> FastAPI:
    service = BusinessService(database)
    bearer = HTTPBearer(auto_error=False)
    telemetry = configured("business")

    @asynccontextmanager
    async def lifespan(_app):
        try:
            database.check()
            yield
        finally:
            if telemetry:
                await asyncio.to_thread(telemetry.close)

    app = FastAPI(title="VoiceResolve Business API", version="1.0.0", lifespan=lifespan)

    if telemetry:
        app.add_middleware(BusinessTelemetry, telemetry=telemetry)

    @app.exception_handler(BusinessError)
    async def business_error(_request: Request, error: BusinessError):
        headers = {"WWW-Authenticate": "Bearer"} if error.status == 401 else None
        return JSONResponse(status_code=error.status, content={"error": error.code}, headers=headers)

    @app.exception_handler(RequestValidationError)
    async def validation_error(_request: Request, _error: RequestValidationError):
        return JSONResponse(status_code=422, content={"error": "invalid_request"})

    @app.exception_handler(psycopg.Error)
    async def database_error(_request: Request, _error: psycopg.Error):
        return JSONResponse(status_code=503, content={"error": "business_unavailable"})

    @app.exception_handler(EmbeddingError)
    async def embedding_error(_request: Request, _error: EmbeddingError):
        return JSONResponse(status_code=503, content={"error": "policy_embedding_unavailable"})

    def repository(tenant_id: str, auth: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)]):
        if auth is None or auth.scheme.lower() != "bearer":
            raise BusinessError(401, "unauthorized")
        with service.authenticated(tenant_id, auth.credentials) as repo:
            yield repo

    Repo = Annotated[ScopedRepository, Depends(repository, scope="function")]
    Limit = Annotated[int, Query(ge=1, le=100)]
    Offset = Annotated[int, Query(ge=0, le=100000)]

    @app.get("/livez")
    def live():
        return {"status": "alive"}

    @app.get("/healthz")
    @app.get("/readyz")
    def health(request: Request):
        try:
            database.check()
        except (psycopg.Error, ValueError, RuntimeError):
            return JSONResponse({"status": "unavailable"}, status_code=503)
        return {"status": "ok" if request.url.path == "/healthz" else "ready"}

    @app.get("/v1/tenants/{tenant_id}/me")
    def me(repo: Repo):
        return asdict(repo.actor)

    @app.get("/v1/tenants/{tenant_id}/settings")
    def settings(repo: Repo):
        return asdict(repo.settings())

    @app.put("/v1/tenants/{tenant_id}/admin/settings")
    def update_tenant_settings(request: TenantSettingsRequest, repo: Repo):
        return asdict(repo.update_settings(**request.model_dump()))

    @app.get("/v1/tenants/{tenant_id}/admin/calls")
    def admin_calls(repo: Repo, limit: Limit = 50, offset: Offset = 0):
        from .admin import call_overview
        return call_overview(repo, limit=limit, offset=offset)

    @app.get("/v1/tenants/{tenant_id}/admin/recordings")
    def admin_recordings(repo: Repo, limit: Limit = 50, offset: Offset = 0):
        from ..telephony.recordings import list_admin_recordings
        return list_admin_recordings(repo, limit=limit, offset=offset)

    @app.post("/v1/tenants/{tenant_id}/admin/investigations")
    def investigate(request: InvestigationRequest, repo: Repo,
                    auth: Annotated[HTTPAuthorizationCredentials, Depends(bearer)]):
        from .investigations import investigation_events
        repo.settings()
        return StreamingResponse(investigation_events(service, repo.actor, auth.credentials, request.query,
                                                       policy_embedder), media_type="application/x-ndjson",
                                 headers={"Cache-Control": "private, no-store"})

    @app.get("/v1/tenants/{tenant_id}/admin/spending")
    def admin_spending(repo: Repo):
        from .spending import spending_report
        return spending_report(repo)

    @app.put("/v1/tenants/{tenant_id}/admin/byok")
    def update_byok(request: ByokRequest, repo: Repo):
        from .spending import save_byok
        return save_byok(repo, request)

    @app.post("/v1/tenants/{tenant_id}/admin/byok/validate")
    def check_byok(repo: Repo):
        from .spending import validate_byok
        return validate_byok(repo)

    @app.delete("/v1/tenants/{tenant_id}/admin/byok")
    def remove_byok(repo: Repo):
        from .spending import disable_byok
        return disable_byok(repo)

    @app.get("/v1/tenants/{tenant_id}/customers")
    def customers(repo: Repo, limit: Limit = 50, offset: Offset = 0):
        return {"items": repo.list("customers", limit=limit, offset=offset)}

    @app.get("/v1/tenants/{tenant_id}/customers/{customer_id}")
    def customer(customer_id: str, repo: Repo):
        return repo.get("customers", customer_id)

    @app.get("/v1/tenants/{tenant_id}/customers/{customer_id}/{resource}")
    def customer_records(customer_id: str, resource: Literal["orders", "payments", "refunds", "tickets"],
                         repo: Repo, limit: Limit = 50, offset: Offset = 0):
        return {"items": repo.list(resource, customer_id, limit=limit, offset=offset)}

    @app.get("/v1/tenants/{tenant_id}/orders/{order_id}")
    def order(order_id: str, repo: Repo):
        return repo.get("orders", order_id)

    @app.get("/v1/tenants/{tenant_id}/payments/{payment_id}")
    def payment(payment_id: str, repo: Repo):
        return repo.get("payments", payment_id)

    @app.get("/v1/tenants/{tenant_id}/refunds/{refund_id}")
    def refund(refund_id: str, repo: Repo):
        return repo.get("refunds", refund_id)

    @app.get("/v1/tenants/{tenant_id}/support/tickets")
    def tickets(repo: Repo, customer_id: str | None = None, limit: Limit = 50, offset: Offset = 0):
        return {"items": repo.list("tickets", customer_id, limit=limit, offset=offset)}

    @app.get("/v1/tenants/{tenant_id}/support/tickets/{ticket_id}")
    def ticket(ticket_id: str, repo: Repo):
        return repo.get("tickets", ticket_id)

    @app.post("/v1/tenants/{tenant_id}/support/tickets", status_code=201)
    def create_ticket(request: TicketRequest, response: Response, repo: Repo,
                      idempotency_key: Annotated[str, Header(alias="Idempotency-Key", min_length=1, max_length=100)]):
        result, created = repo.create_ticket(request.customer_id, request.subject,
                                             request.description, idempotency_key)
        response.status_code = 201 if created else 200
        return result

    @app.post("/v1/tenants/{tenant_id}/policies/search")
    def search_policy(request: PolicyRequest, repo: Repo,
                      auth: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)]):
        gate = ProviderGate(lambda: service.authenticated(repo.actor.tenant_id, auth.credentials))
        adapter = policy_embedder if policy_embedder is not None else OllamaEmbedder.from_env()
        return retrieve(repo, MeteredEmbedder(gate, adapter), **request.model_dump())

    @app.get("/v1/tenants/{tenant_id}/provider-usage")
    def provider_usage(repo: Repo, limit: Limit = 20):
        return usage_report(repo, limit=limit)

    @app.post("/v1/tenants/{tenant_id}/telephony/webhooks/sip-local")
    async def sip_webhook(tenant_id: str, request: Request):
        from ..telephony.webhooks import MAX_BODY, ingest
        if webhook_keys is None:
            raise BusinessError(503, "webhook_not_configured")
        def header(name):
            values = request.headers.getlist(name)
            if len(values) != 1:
                raise BusinessError(401, "webhook_unauthorized")
            return values[0]
        key_id = header("x-voice-key-id")
        timestamp = header("x-voice-timestamp")
        signature = header("x-voice-signature")
        body = bytearray()
        async for chunk in request.stream():
            if len(body) + len(chunk) > MAX_BODY:
                raise BusinessError(413, "webhook_body_too_large")
            body.extend(chunk)
        return await asyncio.to_thread(ingest, database, webhook_keys, tenant_id,
                                       key_id, timestamp, signature, bytes(body), callback_routes=callback_routes)

    @app.get("/v1/tenants/{tenant_id}/telephony/calls/{call_id}")
    def call_status(call_id: str, repo: Repo):
        from ..telephony.calls import report
        return report(repo, call_id=call_id)

    @app.post("/v1/tenants/{tenant_id}/telephony/calls/{call_id}/cancel")
    def call_cancel(call_id: str, repo: Repo):
        from ..telephony.calls import authorize, transition
        authorize(repo)
        row, applied = transition(repo._conn, repo.actor.tenant_id, call_id,
                                  "cancel_requested", "operator", "operator_cancel")
        return {"call_id": row["call_id"], "status": row["status"], "applied": applied}

    @app.get("/v1/tenants/{tenant_id}/telephony/handoffs")
    def handoff_queue(repo: Repo, status: Literal["queued","accepted","resolved"] | None = None, limit: Limit = 50):
        from ..telephony.handoff import list_handoffs
        return {"items":list_handoffs(repo,status,limit)}

    @app.post("/v1/tenants/{tenant_id}/telephony/handoffs/{handoff_id}/{action}")
    def handoff_action(handoff_id: str, action: Literal["accept","resolve"], repo: Repo):
        from ..telephony.handoff import update_handoff
        return update_handoff(repo,handoff_id,action)

    @app.get("/v1/tenants/{tenant_id}/telephony/calls/{call_id}/recording")
    def recording_status(call_id: str, repo: Repo):
        from ..telephony.recordings import metadata
        return metadata(repo,call_id)

    @app.get("/v1/tenants/{tenant_id}/telephony/calls/{call_id}/recording/audio")
    def recording_audio(call_id: str, repo: Repo):
        from ..telephony.recordings import retrieve,wav_bytes
        return Response(content=wav_bytes(retrieve(repo,call_id)),media_type="audio/wav",
                        headers={"Cache-Control":"private, no-store","Content-Disposition":"attachment; filename=call.wav"})

    @app.post("/v1/tenants/{tenant_id}/telephony/calls/{call_id}/recording/revoke")
    def recording_revoke(call_id: str, repo: Repo):
        from ..telephony.recordings import revoke
        return revoke(repo,call_id)

    @app.post("/v1/tenants/{tenant_id}/telephony/recordings/purge")
    def recording_purge(repo: Repo):
        from ..telephony.recordings import purge
        return purge(repo)

    @app.get("/v1/tenants/{tenant_id}/telephony/operation-policy")
    def operation_policy(repo: Repo):
        from ..telephony.operations import policy_report
        return policy_report(repo)

    @app.post("/v1/tenants/{tenant_id}/telephony/operation-policy")
    def operation_policy_update(request: OperationPolicyRequest,repo: Repo):
        from ..telephony.operations import set_policy
        return set_policy(repo,**request.model_dump())

    @app.post("/v1/tenants/{tenant_id}/telephony/billable-quotes")
    def billable_quote(request: BillableQuoteRequest,repo: Repo):
        from ..config import Settings
        from ..telephony.operations import prepare_quote
        return prepare_quote(repo,Settings.from_env(),request.channel,request.destination,
                             request.max_seconds,request.estimate_usd)

    @app.post("/v1/tenants/{tenant_id}/telephony/billable-quotes/{quote_id}/decision")
    def billable_decision(quote_id: str,request: BillableDecisionRequest,repo: Repo):
        from ..telephony.operations import decide_quote
        return decide_quote(repo,quote_id,request.fingerprint,approved=request.approved)

    @app.post("/v1/tenants/{tenant_id}/telephony/billable-quotes/{quote_id}/check")
    def billable_gate(quote_id: str,repo: Repo):
        from ..config import Settings
        from ..telephony.operations import check_billable
        return check_billable(repo,Settings.from_env(),quote_id)

    @app.post("/v1/tenants/{tenant_id}/whatsapp/consents")
    def whatsapp_consent(request: WhatsAppConsentRequest,repo: Repo):
        from ..telephony.whatsapp import consent
        return consent(repo,**request.model_dump())

    @app.post("/v1/tenants/{tenant_id}/whatsapp/notifications")
    def whatsapp_queue(request: WhatsAppQueueRequest,repo: Repo):
        from ..telephony.whatsapp import queue_notification
        return queue_notification(repo,**request.model_dump())

    @app.get("/v1/tenants/{tenant_id}/whatsapp/notifications/{notification_id}")
    def whatsapp_status(notification_id: str,repo: Repo):
        from ..telephony.whatsapp import status
        return status(repo,notification_id=notification_id)

    return app
