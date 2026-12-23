"""Tenant operation admission, local request limits and exact billable review."""

from decimal import Decimal, InvalidOperation
from hashlib import sha256
import json
import re
from uuid import UUID, uuid4

from ..business.service import BusinessError


def _staff(repo, *, admin=False):
    roles = ("tenant_admin",) if admin else ("tenant_admin", "support_agent")
    if repo.actor.role not in roles:
        raise BusinessError(403, "operation_forbidden")


def _lock(conn, tenant):
    conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
                 (f"telephony-operation:{tenant}",))


def _policy(repo):
    row = repo._conn.execute(
        "SELECT * FROM voice_business.operation_policies WHERE tenant_id=%s",
        (repo.actor.tenant_id,),
    ).fetchone()
    if row is None:
        raise BusinessError(403, "operation_policy_missing")
    return row


def _counts(repo):
    rows = repo._conn.execute(
        """SELECT channel,count(*) AS used FROM voice_business.operation_reservations
           WHERE tenant_id=%s AND (created_at AT TIME ZONE 'UTC')::date=(clock_timestamp() AT TIME ZONE 'UTC')::date
           GROUP BY channel""", (repo.actor.tenant_id,),
    ).fetchall()
    return {row["channel"]:row["used"] for row in rows}


def policy_report(repo):
    _staff(repo)
    row = _policy(repo)
    counts = _counts(repo)
    return {**row, "calls_today": counts.get("sip_local", 0),
            "messages_today": counts.get("whatsapp_simulated", 0),
            "actual_external_usd": 0, "paid_dispatch_enabled": False}


def set_policy(repo, *, enabled=None, call_limit=None, message_limit=None):
    _staff(repo, admin=True)
    if any(value is not None and (type(value) is not int or not 0 <= value <= 10000)
           for value in (call_limit,message_limit)):
        raise BusinessError(422,"invalid_operation_limit")
    _lock(repo._conn,repo.actor.tenant_id)
    repo._conn.execute(
        """UPDATE voice_business.operation_policies SET enabled=COALESCE(%s,enabled),
           call_daily_limit=COALESCE(%s,call_daily_limit),message_daily_limit=COALESCE(%s,message_daily_limit),
           updated_at=clock_timestamp() WHERE tenant_id=%s""",
        (enabled,call_limit,message_limit,repo.actor.tenant_id),
    )
    return policy_report(repo)


def require_enabled(repo):
    _staff(repo)
    if not repo.policy.business_enabled or not _policy(repo)["enabled"]:
        raise BusinessError(403,"operation_disabled")


def admit_local(repo, channel, operation_id):
    """Reserve a zero-cost local operation atomically with its caller's state change."""
    _staff(repo)
    if channel not in ("sip_local","whatsapp_simulated"):
        raise BusinessError(403,"external_operations_disabled")
    _lock(repo._conn,repo.actor.tenant_id)
    require_enabled(repo)
    policy=_policy(repo)
    limit=policy["call_daily_limit"] if channel=="sip_local" else policy["message_daily_limit"]
    if _counts(repo).get(channel,0)>=limit:
        raise BusinessError(429,"operation_limit_reached")
    repo._conn.execute(
        """INSERT INTO voice_business.operation_reservations(tenant_id,channel,operation_id,principal_id)
           VALUES (%s,%s,%s,%s)""",(repo.actor.tenant_id,channel,operation_id,repo.actor.principal_id),
    )


def prepare_quote(repo, settings, channel, destination, max_seconds, estimate):
    _staff(repo)
    if channel not in ("pstn","whatsapp") or not re.fullmatch(r"[+A-Za-z0-9._-]{1,64}",destination):
        raise BusinessError(422,"invalid_quote_scope")
    if (type(max_seconds) is not int or (channel=="pstn" and not 1<=max_seconds<=min(180,settings.max_call_seconds))
            or (channel=="whatsapp" and max_seconds!=0)):
        raise BusinessError(422,"invalid_quote_duration")
    try:
        amount=Decimal(str(estimate))
        if not amount.is_finite() or not Decimal("0")<amount<=Decimal("999999") or amount!=amount.quantize(Decimal(".000001")):
            raise InvalidOperation
        amount=amount.quantize(Decimal(".000001"))
    except (InvalidOperation,ValueError):
        raise BusinessError(422,"invalid_quote_estimate") from None
    quote_id=uuid4()
    expiry=repo._conn.execute("SELECT clock_timestamp()+interval '5 minutes' AS expires").fetchone()["expires"]
    scope={"tenant":repo.actor.tenant_id,"principal":repo.actor.principal_id,"quote_id":str(quote_id),
           "channel":channel,"destination":destination,"max_seconds":max_seconds,"estimate_usd":str(amount),
           "expires_at":expiry.isoformat()}
    fingerprint=sha256(json.dumps(scope,sort_keys=True,separators=(",",":")).encode()).hexdigest()
    return repo._conn.execute(
        """INSERT INTO voice_business.billable_quotes(tenant_id,quote_id,principal_id,channel,destination,
           max_seconds,estimate_usd,fingerprint,expires_at,decision) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,'pending') RETURNING *""",
        (repo.actor.tenant_id,quote_id,repo.actor.principal_id,channel,destination,max_seconds,amount,fingerprint,expiry),
    ).fetchone()


def _quote(repo, quote_id, *, lock=False):
    _staff(repo)
    try:
        quote_id=UUID(str(quote_id))
    except ValueError:
        raise BusinessError(404,"billable_quote_not_found") from None
    row=repo._conn.execute(
        """SELECT *,expires_at>clock_timestamp() AS valid FROM voice_business.billable_quotes
           WHERE tenant_id=%s AND quote_id=%s AND (principal_id=%s OR %s='tenant_admin')"""
        + (" FOR UPDATE" if lock else ""),
        (repo.actor.tenant_id,quote_id,repo.actor.principal_id,repo.actor.role),
    ).fetchone()
    if not row:
        raise BusinessError(404,"billable_quote_not_found")
    return row


def decide_quote(repo, quote_id, fingerprint, *, approved):
    _staff(repo,admin=True)
    quote=_quote(repo,quote_id,lock=True)
    if quote["fingerprint"]!=fingerprint:
        raise BusinessError(409,"billable_quote_mismatch")
    if not quote["valid"]:
        raise BusinessError(409,"billable_quote_expired")
    decision="approved" if approved else "rejected"
    if quote["decision"]==decision:
        return {**quote,"applied":False}
    if quote["decision"]!="pending":
        raise BusinessError(409,"billable_quote_already_decided")
    row=repo._conn.execute(
        """UPDATE voice_business.billable_quotes SET decision=%s,decided_by=%s,decided_at=clock_timestamp()
           WHERE tenant_id=%s AND quote_id=%s RETURNING *""",
        (decision,repo.actor.principal_id,repo.actor.tenant_id,quote["quote_id"]),
    ).fetchone()
    return {**row,"applied":True}


def check_billable(repo,settings,quote_id):
    """Validate exact, time-limited approval; no external adapter is provisioned."""
    quote=_quote(repo,quote_id)
    if not quote["valid"]:
        raise BusinessError(409,"billable_quote_expired")
    if quote["decision"]!="approved":
        raise BusinessError(403,"billable_approval_required")
    require_enabled(repo)
    channel_enabled=settings.pstn_enabled if quote["channel"]=="pstn" else settings.whatsapp_enabled
    if settings.local_only or not settings.allow_paid_providers or not channel_enabled:
        raise BusinessError(403,"external_operations_disabled")
    if quote["estimate_usd"]>settings.monthly_external_budget_usd:
        raise BusinessError(403,"external_budget_exceeded")
    raise BusinessError(503,"billable_provider_unavailable")
