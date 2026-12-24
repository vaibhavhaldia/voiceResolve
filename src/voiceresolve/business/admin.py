"""Read-only tenant call summaries for the authenticated admin dashboard."""


def call_overview(repo, *, limit=50, offset=0):
    repo.settings()
    tenant = repo.actor.tenant_id
    fields = "call_id,principal_id,destination,codec,provider_mode,status,created_at,updated_at,ended_at"
    active = repo._conn.execute(
        f"""SELECT {fields} FROM voice_business.telephony_calls WHERE tenant_id=%s AND ended_at IS NULL
            ORDER BY created_at DESC,call_id DESC LIMIT %s""", (tenant, limit),
    ).fetchall()
    recent = repo._conn.execute(
        f"""SELECT {fields} FROM voice_business.telephony_calls WHERE tenant_id=%s AND ended_at IS NOT NULL
            ORDER BY ended_at DESC,call_id DESC LIMIT %s OFFSET %s""", (tenant, limit, offset),
    ).fetchall()
    counts = repo._conn.execute(
        """SELECT count(*) FILTER (WHERE ended_at IS NULL) AS active_count,
                  count(*) FILTER (WHERE ended_at IS NOT NULL) AS recent_count
           FROM voice_business.telephony_calls WHERE tenant_id=%s""", (tenant,),
    ).fetchone()
    return {"active": active, "recent": recent, **counts}
