"""Verified missed-call eligibility, durable consent and callback dispatch guard."""

from datetime import datetime, timezone
from pathlib import Path
from uuid import UUID

from ..business.service import BusinessError
from ..telephony.calls import reserve as reserve_call
from ..telephony.inbound import InboundRoutes
from ..telephony.outbound import CallStore
from .store import enqueue, staff

CALLBACK_WINDOW_SECONDS = 1800
CALLBACK_COOLDOWN_SECONDS = 300
DEFAULT_ROUTES = Path("config/telephony/inbound-routes.json")


def _destination_lock(conn, tenant, destination):
    conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))",
                 (f"callback-destination:{tenant}:{destination}",))


def set_consent(repo, routes, destination, enabled, valid_minutes):
    staff(repo, admin=True)
    if not isinstance(destination,str) or not destination.isascii() or not destination.isdecimal() or not 1<=len(destination)<=15:
        raise BusinessError(422,"invalid_callback_destination")
    if enabled and routes.resolve(destination)!=repo.actor.tenant_id:
        raise BusinessError(403,"callback_destination_forbidden")
    if not 1<=valid_minutes<=1440:
        raise BusinessError(422,"invalid_consent_duration")
    conn=repo._conn
    _destination_lock(conn,repo.actor.tenant_id,destination)
    return conn.execute(
        """INSERT INTO voice_business.callback_consents(tenant_id,destination,granted_by,enabled,expires_at)
           VALUES (%s,%s,%s,%s,clock_timestamp()+%s*interval '1 minute')
           ON CONFLICT(tenant_id,destination) DO UPDATE SET granted_by=EXCLUDED.granted_by,
           enabled=EXCLUDED.enabled,expires_at=EXCLUDED.expires_at,updated_at=clock_timestamp()
           RETURNING *""",
        (repo.actor.tenant_id,destination,repo.actor.principal_id,enabled,valid_minutes),
    ).fetchone()


def _consent(conn,tenant,destination):
    return conn.execute(
        """SELECT granted_by FROM voice_business.callback_consents
           WHERE tenant_id=%s AND destination=%s AND enabled AND expires_at>clock_timestamp()""",
        (tenant,destination),
    ).fetchone()


def _eligibility(conn,tenant,event,routes,occurred):
    if not event.verified_destination:
        return "unverified_destination",None
    if routes.resolve(event.destination)!=tenant:
        return "destination_forbidden",None
    policy=conn.execute("SELECT business_enabled FROM voice_business.tenants WHERE tenant_id=%s",(tenant,)).fetchone()
    if not policy or not policy["business_enabled"]:
        return "business_disabled",None
    operation=conn.execute("SELECT enabled FROM voice_business.operation_policies WHERE tenant_id=%s",(tenant,)).fetchone()
    if not operation or not operation["enabled"]:
        return "operation_disabled",None
    now=conn.execute("SELECT clock_timestamp() AS now").fetchone()["now"]
    age=(now-occurred).total_seconds()
    if age< -300 or age>CALLBACK_WINDOW_SECONDS:
        return "outside_callback_window",None
    consent=_consent(conn,tenant,event.destination)
    if not consent:
        return "consent_required",None
    recent=conn.execute(
        """SELECT 1 FROM voice_business.missed_calls WHERE tenant_id=%s AND destination=%s
           AND eligibility='eligible' AND created_at>clock_timestamp()-%s*interval '1 second' LIMIT 1""",
        (tenant,event.destination,CALLBACK_COOLDOWN_SECONDS),
    ).fetchone()
    if recent:
        return "callback_cooldown",None
    return "eligible",consent["granted_by"]


def _result(conn,tenant,event_id,call,duplicate,duplicate_call):
    row=conn.execute("SELECT job_id,status FROM voice_business.jobs WHERE tenant_id=%s AND kind='missed_callback' AND dedupe_key=%s",
                     (tenant,"missed-"+str(call["inbound_call_id"]))).fetchone()
    return {"event_id":event_id,"inbound_call_id":call["inbound_call_id"],"duplicate":duplicate,
            "duplicate_call":duplicate_call,"eligibility":call["eligibility"],
            "job_id":row["job_id"] if row else None,"job_status":row["status"] if row else None}


def ingest_missed(conn,tenant,event,key_id,fingerprint,signed_at,routes=None):
    # The caller has verified HMAC and holds the tenant/event advisory lock.
    if not conn.execute("SELECT 1 FROM voice_business.tenants WHERE tenant_id=%s",(tenant,)).fetchone():
        raise BusinessError(404,"tenant_not_found")
    if routes is None:
        routes=InboundRoutes.load(DEFAULT_ROUTES)
    existing=conn.execute(
        """SELECT r.body_sha256,c.* FROM voice_business.missed_webhook_receipts r
           JOIN voice_business.missed_calls c USING(tenant_id,inbound_call_id)
           WHERE r.tenant_id=%s AND r.event_id=%s""",(tenant,event.event_id)).fetchone()
    if existing:
        if existing["body_sha256"]!=fingerprint:
            raise BusinessError(409,"webhook_event_conflict")
        return _result(conn,tenant,event.event_id,existing,True,True)
    call_id=UUID(event.inbound_call_id)
    occurred=datetime.fromtimestamp(event.occurred_at,timezone.utc)
    # Serialize by inbound-call ID as well as destination so conflicting variants cannot race.
    conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))",
                 (f"missed-call:{tenant}:{call_id}",))
    _destination_lock(conn,tenant,event.destination)
    row=conn.execute("SELECT * FROM voice_business.missed_calls WHERE tenant_id=%s AND inbound_call_id=%s",
                     (tenant,call_id)).fetchone()
    duplicate_call=row is not None
    if row:
        if (row["destination"],row["reason"],row["verified_destination"],row["occurred_at"]) != (
                event.destination,event.reason,event.verified_destination,occurred):
            raise BusinessError(409,"missed_call_conflict")
    else:
        eligibility,principal=_eligibility(conn,tenant,event,routes,occurred)
        row=conn.execute(
            """INSERT INTO voice_business.missed_calls(tenant_id,inbound_call_id,destination,reason,
                      verified_destination,eligibility,occurred_at) VALUES (%s,%s,%s,%s,%s,%s,%s) RETURNING *""",
            (tenant,call_id,event.destination,event.reason,event.verified_destination,eligibility,occurred),
        ).fetchone()
        if eligibility=="eligible":
            enqueue(conn,tenant,principal,"missed_callback","missed-"+str(call_id),{"inbound_call_id":str(call_id)})
    conn.execute(
        """INSERT INTO voice_business.missed_webhook_receipts
           (tenant_id,event_id,inbound_call_id,key_id,body_sha256,signed_at) VALUES (%s,%s,%s,%s,%s,%s)""",
        (tenant,event.event_id,call_id,key_id,fingerprint,signed_at),
    )
    return _result(conn,tenant,event.event_id,row,False,duplicate_call)


class CallbackCallStore(CallStore):
    """Revalidate eligibility inside the exact outbound admission transaction."""

    def __init__(self,toolkit,job):
        super().__init__(toolkit)
        self.job=job

    def reserve(self,routes,request,approved):
        with self.toolkit.authenticated() as repo:
            conn=repo._conn
            tenant=repo.actor.tenant_id
            _destination_lock(conn,tenant,request.destination)
            row=conn.execute(
                """SELECT j.status,j.claim_token,(j.lease_until>clock_timestamp()) AS lease_valid,
                          c.destination,c.eligibility,c.verified_destination,
                          (c.occurred_at>=clock_timestamp()-%s*interval '1 second') AS timely
                   FROM voice_business.jobs j JOIN voice_business.missed_calls c
                     ON c.tenant_id=j.tenant_id AND c.inbound_call_id=(j.payload->>'inbound_call_id')::uuid
                   WHERE j.tenant_id=%s AND j.job_id=%s AND j.kind='missed_callback'""",
                (CALLBACK_WINDOW_SECONDS,tenant,self.job["job_id"]),
            ).fetchone()
            if not row or row["status"]!="running" or row["claim_token"]!=self.job["claim_token"] or not row["lease_valid"]:
                raise BusinessError(409,"callback_lease_lost")
            if (row["eligibility"]!="eligible" or not row["verified_destination"]
                    or row["destination"]!=request.destination or not row["timely"] or not repo.policy.business_enabled):
                raise BusinessError(403,"callback_ineligible")
            if not _consent(conn,tenant,request.destination):
                raise BusinessError(403,"callback_consent_revoked")
            return reserve_call(repo,routes,request,approved)
