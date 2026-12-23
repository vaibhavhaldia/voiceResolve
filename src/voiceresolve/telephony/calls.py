"""Durable, tenant-scoped outbound call admission and monotonic lifecycle."""

from dataclasses import dataclass
from hashlib import sha256
import json
from uuid import UUID, uuid4

from ..business.service import BusinessError, IDEMPOTENCY_KEY

TERMINAL = frozenset(("completed", "rejected", "failed", "timed_out", "cancelled"))
PROVIDER_STATES = frozenset(("ringing", "answered", *TERMINAL))
TRANSITIONS = {
    "dialing": PROVIDER_STATES | {"cancel_requested"},
    "ringing": TERMINAL | {"answered", "cancel_requested"},
    "answered": TERMINAL | {"cancel_requested"},
    "cancel_requested": TERMINAL,
}


@dataclass(frozen=True)
class OutboundRequest:
    request_id: str
    destination: str
    codec: str
    provider_mode: str
    max_seconds: int
    input_sha256: str
    recording_retention_days: int | None = None

    def digest(self):
        payload = {"destination": self.destination, "codec": self.codec, "provider_mode": self.provider_mode,
                   "max_seconds": self.max_seconds, "input_sha256": self.input_sha256}
        if self.recording_retention_days is not None:
            payload["recording_retention_days"] = self.recording_retention_days
        return sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def authorize(repo):
    if repo.actor.role not in ("tenant_admin", "support_agent"):
        raise BusinessError(403, "outbound_forbidden")


def _event(conn, call, source, detail):
    conn.execute(
        """INSERT INTO voice_business.telephony_call_events
           (tenant_id,call_id,sequence,status,source,detail) VALUES (%s,%s,%s,%s,%s,%s)""",
        (call["tenant_id"], call["call_id"], call["sequence"], call["status"], source, detail),
    )


def reserve(repo, routes, request: OutboundRequest, approved: bool):
    authorize(repo)
    if not repo.policy.business_enabled:
        raise BusinessError(403, "outbound_forbidden")
    if not approved:
        raise BusinessError(403, "outbound_approval_required")
    if not IDEMPOTENCY_KEY.fullmatch(request.request_id):
        raise BusinessError(422, "invalid_request_id")
    if routes.resolve(request.destination) != repo.actor.tenant_id:
        raise BusinessError(403, "outbound_destination_forbidden")
    if (request.codec not in ("PCMU", "PCMA") or request.provider_mode not in ("fake", "local")
            or type(request.max_seconds) is not int or request.max_seconds <= 0):
        raise BusinessError(422, "invalid_outbound_request")
    if request.recording_retention_days is not None:
        from .recordings import MAX_RETENTION_DAYS, MAX_RECORD_SECONDS
        if (type(request.recording_retention_days) is not int
                or not 1 <= request.recording_retention_days <= MAX_RETENTION_DAYS
                or request.max_seconds > MAX_RECORD_SECONDS):
            raise BusinessError(422, "invalid_recording_retention_or_duration")
    conn = repo._conn
    fingerprint = request.digest()
    row = conn.execute(
        """INSERT INTO voice_business.telephony_calls
           (tenant_id,call_id,principal_id,request_id,request_sha256,destination,codec,provider_mode,max_seconds,status,sequence)
           VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,'dialing',1)
           ON CONFLICT (tenant_id,principal_id,request_id) DO NOTHING RETURNING *""",
        (repo.actor.tenant_id, uuid4(), repo.actor.principal_id, request.request_id, fingerprint,
         request.destination, request.codec, request.provider_mode, request.max_seconds),
    ).fetchone()
    if row:
        from .operations import admit_local
        admit_local(repo, "sip_local", row["call_id"])
        _event(conn, row, "outbound", "approved_local_dispatch")
        if request.recording_retention_days is not None:
            from .recordings import grant
            grant(repo, row["call_id"], request.recording_retention_days)
        return row, True
    row = conn.execute(
        """SELECT * FROM voice_business.telephony_calls
           WHERE tenant_id=%s AND principal_id=%s AND request_id=%s""",
        (repo.actor.tenant_id, repo.actor.principal_id, request.request_id),
    ).fetchone()
    if row is None or row["request_sha256"] != fingerprint:
        raise BusinessError(409, "outbound_idempotency_conflict")
    return row, False


def load_call(conn, tenant, call_id, *, lock=False):
    try:
        call_id = UUID(str(call_id))
    except (TypeError, ValueError):
        raise BusinessError(404, "call_not_found") from None
    row = conn.execute(
        "SELECT * FROM voice_business.telephony_calls WHERE tenant_id=%s AND call_id=%s"
        + (" FOR UPDATE" if lock else ""), (tenant, call_id),
    ).fetchone()
    if row is None:
        raise BusinessError(404, "call_not_found")
    return row


def transition(conn, tenant, call_id, status, source, detail):
    """Serialize one monotonic state change and its journal entry atomically."""
    row = load_call(conn, tenant, call_id, lock=True)
    if status not in TRANSITIONS.get(row["status"], ()):
        return row, False
    row = conn.execute(
        """UPDATE voice_business.telephony_calls SET status=%s,sequence=sequence+1,
                  updated_at=clock_timestamp(),
                  ended_at=CASE WHEN %s THEN clock_timestamp() ELSE NULL END
           WHERE tenant_id=%s AND call_id=%s RETURNING *""",
        (status, status in TERMINAL, tenant, row["call_id"]),
    ).fetchone()
    _event(conn, row, source, detail)
    return row, True


def report(repo, *, call_id=None, request_id=None):
    authorize(repo)
    conn = repo._conn
    if call_id is not None:
        row = load_call(conn, repo.actor.tenant_id, call_id, lock=True)
    else:
        row = conn.execute(
            """SELECT * FROM voice_business.telephony_calls
               WHERE tenant_id=%s AND principal_id=%s AND request_id=%s FOR UPDATE""",
            (repo.actor.tenant_id, repo.actor.principal_id, request_id),
        ).fetchone()
        if row is None:
            raise BusinessError(404, "call_not_found")
    events = conn.execute(
        """SELECT sequence,status,source,detail,created_at FROM voice_business.telephony_call_events
           WHERE tenant_id=%s AND call_id=%s ORDER BY sequence""",
        (repo.actor.tenant_id, row["call_id"]),
    ).fetchall()
    handoff = conn.execute("SELECT * FROM voice_business.telephony_handoffs WHERE tenant_id=%s AND call_id=%s",
                           (repo.actor.tenant_id, row["call_id"])).fetchone()
    from .recordings import metadata
    try:
        recording = metadata(repo, row["call_id"])
    except BusinessError as error:
        if error.code != "recording_not_found":
            raise
        recording = None
    return {**row, "events": events, "handoff": handoff, "recording": recording,
            "channel": "sip_local", "pstn_enabled": False}
