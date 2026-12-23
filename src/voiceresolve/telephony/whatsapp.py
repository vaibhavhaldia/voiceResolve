"""Consent-gated, template-only WhatsApp simulator with durable delivery."""

from hashlib import sha256
import json
import re
from uuid import UUID, uuid4

from ..business.service import BusinessError, IDEMPOTENCY_KEY
from ..jobs.store import enqueue
from .operations import require_enabled, admit_local, _staff

TEMPLATES=("ticket_confirmation","ticket_followup")
RECIPIENT=re.compile(r"demo-[a-z0-9-]{1,40}")


def _lock(conn,tenant,customer):
    conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))",
                 (f"whatsapp-consent:{tenant}:{customer}",))


def consent(repo,customer_id,recipient,enabled,valid_minutes):
    _staff(repo,admin=True)
    repo.get("customers",customer_id)
    if not RECIPIENT.fullmatch(recipient) or not 1<=valid_minutes<=1440:
        raise BusinessError(422,"invalid_whatsapp_consent")
    _lock(repo._conn,repo.actor.tenant_id,customer_id)
    return repo._conn.execute(
        """INSERT INTO voice_business.whatsapp_consents(tenant_id,customer_id,recipient,enabled,granted_by,expires_at)
           VALUES (%s,%s,%s,%s,%s,clock_timestamp()+%s*interval '1 minute')
           ON CONFLICT(tenant_id,customer_id) DO UPDATE SET recipient=EXCLUDED.recipient,
           enabled=EXCLUDED.enabled,granted_by=EXCLUDED.granted_by,expires_at=EXCLUDED.expires_at,
           updated_at=clock_timestamp() RETURNING *""",
        (repo.actor.tenant_id,customer_id,recipient,enabled,repo.actor.principal_id,valid_minutes),
    ).fetchone()


def _contact(repo,customer_id):
    return repo._conn.execute(
        """SELECT recipient FROM voice_business.whatsapp_consents WHERE tenant_id=%s AND customer_id=%s
           AND enabled AND expires_at>clock_timestamp()""",
        (repo.actor.tenant_id,customer_id),
    ).fetchone()


def _body(ticket,template):
    if template=="ticket_confirmation":
        return f"VoiceResolve support has received ticket {ticket['ticket_id']}. Please retain this reference."
    return (f"VoiceResolve support update: ticket {ticket['ticket_id']} has status "
            f"{ticket['status'].replace('_',' ')}. Please contact authorized support for assistance.")


def _report(repo,row):
    job=repo._conn.execute(
        """SELECT job_id,status FROM voice_business.jobs WHERE tenant_id=%s AND kind='whatsapp_notification'
           AND dedupe_key=%s""",
        (row["tenant_id"],"whatsapp-"+str(row["notification_id"])),
    ).fetchone()
    return {**row,"job_id":job["job_id"] if job else None,"job_status":job["status"] if job else None,
            "delivery_mode":"local_simulator","external_cost_usd":0}


def queue_notification(repo,ticket_id,template,request_id,approved):
    _staff(repo)
    if not approved:
        raise BusinessError(403,"notification_approval_required")
    if template not in TEMPLATES or not IDEMPOTENCY_KEY.fullmatch(request_id):
        raise BusinessError(422,"invalid_notification_request")
    ticket=repo.get("tickets",ticket_id)
    tenant=repo.actor.tenant_id
    actor=repo.actor.principal_id
    conn=repo._conn
    _lock(conn,tenant,ticket["customer_id"])
    # A repeated request remains inspectable even after the recipient withdraws consent.
    previous=conn.execute(
        """SELECT * FROM voice_business.whatsapp_notifications WHERE tenant_id=%s AND principal_id=%s AND request_id=%s""",
        (tenant,actor,request_id),
    ).fetchone()
    if previous:
        if previous["ticket_id"]!=ticket_id or previous["template"]!=template:
            raise BusinessError(409,"notification_idempotency_conflict")
        return {**_report(repo,previous),"created":False}
    require_enabled(repo)
    contact=_contact(repo,ticket["customer_id"])
    if contact is None:
        raise BusinessError(403,"whatsapp_consent_required")
    recipient=contact["recipient"]
    body=_body(ticket,template)
    fingerprint=sha256(json.dumps({"ticket_id":ticket_id,"template":template,"recipient":recipient,"body":body},
                                  sort_keys=True,separators=(",",":")).encode()).hexdigest()
    row=conn.execute(
        """INSERT INTO voice_business.whatsapp_notifications(tenant_id,notification_id,principal_id,request_id,
           request_sha256,customer_id,ticket_id,recipient,template,ticket_status,body,status)
           VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,'queued')
           ON CONFLICT DO NOTHING RETURNING *""",
        (tenant,uuid4(),actor,request_id,fingerprint,ticket["customer_id"],ticket_id,recipient,template,ticket["status"],body),
    ).fetchone()
    if row is None:
        row=conn.execute(
            "SELECT * FROM voice_business.whatsapp_notifications WHERE tenant_id=%s AND principal_id=%s AND request_id=%s",
            (tenant,actor,request_id),
        ).fetchone()
        if row is None and template=="ticket_confirmation":
            row=conn.execute(
                """SELECT * FROM voice_business.whatsapp_notifications WHERE tenant_id=%s AND ticket_id=%s
                   AND template='ticket_confirmation' AND status IN ('queued','simulated_delivered')""",
                (tenant,ticket_id),
            ).fetchone()
        if row is None or row["request_sha256"]!=fingerprint:
            raise BusinessError(409,"notification_idempotency_conflict")
        return {**_report(repo,row),"created":False}
    enqueue(conn,tenant,actor,"whatsapp_notification","whatsapp-"+str(row["notification_id"]),
            {"notification_id":str(row["notification_id"])})
    return {**_report(repo,row),"created":True}


def status(repo,*, notification_id=None,request_id=None):
    _staff(repo)
    if notification_id:
        try:
            uid=UUID(str(notification_id))
        except ValueError:
            raise BusinessError(404,"notification_not_found") from None
        row=repo._conn.execute("SELECT * FROM voice_business.whatsapp_notifications WHERE tenant_id=%s AND notification_id=%s",
                               (repo.actor.tenant_id,uid)).fetchone()
    else:
        row=repo._conn.execute(
            "SELECT * FROM voice_business.whatsapp_notifications WHERE tenant_id=%s AND principal_id=%s AND request_id=%s",
            (repo.actor.tenant_id,repo.actor.principal_id,request_id),
        ).fetchone()
    if row is None:
        raise BusinessError(404,"notification_not_found")
    return _report(repo,row)


def dispatch(repo,job):
    """Commit delivery and local admission together; a recovered task observes the same delivery."""
    _staff(repo)
    conn=repo._conn
    tenant=repo.actor.tenant_id
    notification_id=UUID(job["payload"]["notification_id"])
    row=conn.execute("SELECT * FROM voice_business.whatsapp_notifications WHERE tenant_id=%s AND notification_id=%s",
                     (tenant,notification_id)).fetchone()
    if row is None:
        raise BusinessError(404,"notification_not_found")
    _lock(conn,tenant,row["customer_id"])
    row=conn.execute("SELECT * FROM voice_business.whatsapp_notifications WHERE tenant_id=%s AND notification_id=%s FOR UPDATE",
                     (tenant,notification_id)).fetchone()
    if row["status"]!="queued":
        return row
    claim=conn.execute(
        """SELECT 1 FROM voice_business.jobs WHERE tenant_id=%s AND job_id=%s AND status='running'
           AND claim_token=%s AND lease_until>clock_timestamp() AND kind='whatsapp_notification'""",
        (tenant,job["job_id"],job["claim_token"]),
    ).fetchone()
    if claim is None:
        raise BusinessError(409,"notification_lease_lost")
    contact=_contact(repo,row["customer_id"])
    detail=None
    if contact is None or contact["recipient"]!=row["recipient"]:
        detail="whatsapp_consent_revoked"
    else:
        try:
            require_enabled(repo)
            ticket=repo.get("tickets",row["ticket_id"])
            if row["template"]=="ticket_followup" and ticket["status"]!=row["ticket_status"]:
                detail="ticket_status_changed"
            else:
                admit_local(repo,"whatsapp_simulated",notification_id)
        except BusinessError as error:
            if error.code not in ("operation_disabled","operation_limit_reached"):
                raise
            detail=error.code
    if detail:
        return conn.execute(
            """UPDATE voice_business.whatsapp_notifications SET status='skipped',detail=%s
               WHERE tenant_id=%s AND notification_id=%s RETURNING *""",
            (detail,tenant,notification_id),
        ).fetchone()
    return conn.execute(
        """UPDATE voice_business.whatsapp_notifications SET status='simulated_delivered',
           delivered_at=clock_timestamp(),detail='local_simulator_delivered'
           WHERE tenant_id=%s AND notification_id=%s RETURNING *""",(tenant,notification_id),
    ).fetchone()
