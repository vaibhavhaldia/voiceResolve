"""Tenant-bound local provider authorization and append-only usage reservations."""

import asyncio
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from time import perf_counter
from uuid import uuid4

from psycopg.types.json import Jsonb

from ..providers.platform import select_voice
from .database import connect
from .service import BusinessError

PROVIDERS = {"embedding": "ollama", "stt": "whisper", "tts": "platform"}
_request_id = ContextVar("business_provider_request_id", default=None)


@contextmanager
def provider_request(request_id):
    token = _request_id.set(request_id)
    try:
        yield
    finally:
        _request_id.reset(token)


@dataclass(frozen=True)
class Reservation:
    tenant: str
    principal: str
    call_id: str
    request_id: str
    capability: str
    provider: str
    model: str
    operation: str


class ProviderGate:
    def __init__(self, authenticated):
        self.authenticated = authenticated

    @staticmethod
    def _event(repo, reservation, sequence, status, metrics):
        if (repo.actor.tenant_id, repo.actor.principal_id) != (reservation.tenant, reservation.principal):
            raise BusinessError(403, "provider_scope_mismatch")
        repo._conn.execute(
            """INSERT INTO voice_business.provider_usage_events
               (tenant_id,principal_id,call_id,sequence,request_id,capability,provider,model,operation,status,metrics)
               VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
            (reservation.tenant, reservation.principal, reservation.call_id, sequence,
             reservation.request_id, reservation.capability, reservation.provider, reservation.model,
             reservation.operation, status, Jsonb(metrics)),
        )

    def reserve(self, capability, provider, model, operation, metrics, *, turn=None):
        if PROVIDERS.get(capability) != provider:
            raise BusinessError(403, "provider_disabled")
        with self.authenticated() as repo:
            if turn is not None and turn.tenant_id != repo.actor.tenant_id:
                raise BusinessError(403, "provider_scope_mismatch")
            if not repo.policy.business_enabled:
                raise BusinessError(403, "business_disabled")
            allowed = repo._conn.execute(
                "SELECT enabled FROM voice_business.provider_access WHERE tenant_id=%s AND capability=%s AND provider=%s",
                (repo.actor.tenant_id, capability, provider),
            ).fetchone()
            if not allowed or not allowed["enabled"]:
                raise BusinessError(403, "provider_disabled")
            reservation = Reservation(repo.actor.tenant_id, repo.actor.principal_id, str(uuid4()),
                                      turn.turn_id if turn else (_request_id.get() or uuid4().hex),
                                      capability, provider, model, operation)
            self._event(repo, reservation, 1, "reserved", metrics)
        return reservation

    def finish(self, reservation, status, metrics):
        with self.authenticated() as repo:
            self._event(repo, reservation, 2, status, metrics)


def set_provider_access(admin_dsn, tenant, capability, enabled):
    if capability not in PROVIDERS:
        raise ValueError("Unsupported local provider capability")
    with connect(admin_dsn) as conn:
        row = conn.execute(
            """UPDATE voice_business.provider_access SET enabled=%s
               WHERE tenant_id=%s AND capability=%s RETURNING tenant_id,capability,provider,enabled""",
            (enabled, tenant, capability),
        ).fetchone()
        if row is None:
            raise ValueError("Unknown tenant/provider capability")
        return row


def usage_report(repo, *, limit=20):
    if not 1 <= limit <= 100:
        raise ValueError("Usage limit must be 1–100")
    access = repo._conn.execute(
        """SELECT capability,provider,enabled FROM voice_business.provider_access
           WHERE tenant_id=%s ORDER BY capability""", (repo.actor.tenant_id,),
    ).fetchall()
    groups = repo._conn.execute(
        """SELECT capability,provider,operation,
               count(*) FILTER (WHERE status='reserved') AS reserved,
               count(*) FILTER (WHERE status='succeeded') AS succeeded,
               count(*) FILTER (WHERE status='failed') AS failed,
               count(*) FILTER (WHERE status='cancelled') AS cancelled
           FROM voice_business.provider_usage_events WHERE tenant_id=%s
           GROUP BY capability,provider,operation ORDER BY capability,operation""",
        (repo.actor.tenant_id,),
    ).fetchall()
    for group in groups:
        group["pending"] = group["reserved"] - group["succeeded"] - group["failed"] - group["cancelled"]
    rows = repo._conn.execute(
        """SELECT principal_id,call_id::text,sequence,request_id,capability,provider,model,operation,status,metrics,created_at
           FROM voice_business.provider_usage_events WHERE tenant_id=%s
           ORDER BY created_at DESC,call_id,sequence DESC LIMIT %s""",
        (repo.actor.tenant_id, limit),
    ).fetchall()
    return {"tenant_id": repo.actor.tenant_id,
            "scope": "tenant" if repo.actor.role == "tenant_admin" else "principal",
            "access": access, "summary": groups, "recent_events": rows,
            "external_cost_usd": 0, "local_compute_cost_usd": None}


class MeteredEmbedder:
    """Authorize both model discovery and embedding inference before a call."""
    def __init__(self, gate, adapter):
        self.gate = gate
        self.adapter = adapter
        self.model = getattr(adapter, "model", "injected-test")
        self.request_id = _request_id.get() or uuid4().hex

    def _invoke(self, operation, model, metrics, action, measure):
        with provider_request(self.request_id):
            reservation = self.gate.reserve("embedding", "ollama", model, operation, metrics)
        started = perf_counter()
        try:
            result = action()
            actual = measure(result)
        except BaseException:
            self.gate.finish(reservation, "failed", {"elapsed_ms": (perf_counter() - started) * 1000})
            raise
        self.gate.finish(reservation, "succeeded", {**actual, "elapsed_ms": (perf_counter() - started) * 1000})
        return result

    def identity(self):
        return self._invoke("identity", self.model, {}, self.adapter.identity,
                            lambda result: {"model_digest": result.digest})

    def embed(self, texts, *, query, identity):
        return self._invoke("embed", identity.model,
                            {"input_items": len(texts), "input_bytes": sum(len(t.encode("utf-8")) for t in texts)},
                            lambda: self.adapter.embed(texts, query=query, identity=identity),
                            lambda result: {"output_items": len(result), "vector_dimensions": len(result[0]),
                                            "model_digest": identity.digest})


async def _meter_async(gate, capability, model, operation, metrics, turn, action, measure):
    # A committed reservation survives cancellation and process interruption.
    reservation = await asyncio.to_thread(gate.reserve, capability, PROVIDERS[capability], model,
                                          operation, metrics, turn=turn)
    started = perf_counter()
    try:
        result = await action()
        actual = measure(result)
    except BaseException as error:
        status = "cancelled" if isinstance(error, asyncio.CancelledError) else "failed"
        await asyncio.to_thread(gate.finish, reservation, status, {"elapsed_ms": (perf_counter() - started) * 1000})
        raise
    await asyncio.to_thread(gate.finish, reservation, "succeeded",
                            {**actual, "elapsed_ms": (perf_counter() - started) * 1000})
    return result


class MeteredSTT:
    def __init__(self, gate, adapter, settings):
        self.gate, self.adapter, self.settings = gate, adapter, settings

    async def transcribe(self, audio, turn):
        return await _meter_async(self.gate, "stt", self.settings.stt_model, "transcribe",
                                  {"input_audio_ms": audio.duration_seconds * 1000}, turn,
                                  lambda: self.adapter.transcribe(audio, turn),
                                  lambda result: {"output_chars": len(result.text)})


class MeteredTTS:
    def __init__(self, gate, adapter, settings):
        self.gate, self.adapter, self.settings = gate, adapter, settings

    async def synthesize(self, text, turn):
        model = select_voice(self.settings, text)
        return await _meter_async(self.gate, "tts", model, "synthesize", {"input_chars": len(text)}, turn,
                                  lambda: self.adapter.synthesize(text, turn),
                                  lambda result: {"output_audio_ms": result.duration_seconds * 1000})
