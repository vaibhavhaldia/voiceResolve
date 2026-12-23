"""PostgreSQL job journal, leased execution and transactional broker outbox."""

from contextlib import contextmanager
from uuid import UUID, uuid4

from psycopg.types.json import Jsonb

from ..business.database import set_scope
from ..business.provision import valid_tenant
from ..business.service import BusinessError, IDEMPOTENCY_KEY

TERMINAL = frozenset(("succeeded", "failed", "skipped", "uncertain"))
MAX_ATTEMPTS = 3
LEASE_SECONDS = 90
REPUBLISH_SECONDS = 15


@contextmanager
def worker_scope(database, tenant):
    if not valid_tenant(tenant):
        raise ValueError("Invalid worker tenant")
    with database.transaction() as conn:
        set_scope(conn, tenant, "telephony_worker")
        yield conn


def _event(conn, row, detail):
    conn.execute(
        """INSERT INTO voice_business.job_events (tenant_id,job_id,sequence,status,attempt,detail)
           VALUES (%s,%s,%s,%s,%s,%s)""",
        (row["tenant_id"], row["job_id"], row["sequence"], row["status"], row["attempts"], detail),
    )


def enqueue(conn, tenant, principal, kind, key, payload, max_attempts=MAX_ATTEMPTS):
    if not IDEMPOTENCY_KEY.fullmatch(key):
        raise BusinessError(422, "invalid_job_key")
    row = conn.execute(
        """INSERT INTO voice_business.jobs
           (tenant_id,job_id,principal_id,kind,dedupe_key,payload,status,max_attempts,sequence)
           VALUES (%s,%s,%s,%s,%s,%s,'queued',%s,1)
           ON CONFLICT (tenant_id,kind,dedupe_key) DO NOTHING RETURNING *""",
        (tenant, uuid4(), principal, kind, key, Jsonb(payload), max_attempts),
    ).fetchone()
    if row:
        conn.execute("INSERT INTO voice_business.job_outbox(tenant_id,job_id) VALUES (%s,%s)",
                     (tenant,row["job_id"]))
        _event(conn, row, "enqueued")
        return row, True
    row = conn.execute("""SELECT * FROM voice_business.jobs WHERE tenant_id=%s AND kind=%s AND dedupe_key=%s""",
                       (tenant,kind,key)).fetchone()
    if row is None or row["payload"] != payload or row["max_attempts"] != max_attempts:
        raise BusinessError(409, "job_idempotency_conflict")
    return row, False


def staff(repo, *, admin=False):
    roles = ("tenant_admin",) if admin else ("tenant_admin","support_agent")
    if repo.actor.role not in roles:
        raise BusinessError(403, "jobs_forbidden")


def enqueue_fixture(repo, key, fail_first):
    staff(repo)
    if type(fail_first) is not int or not 0 <= fail_first <= MAX_ATTEMPTS:
        raise BusinessError(422, "invalid_fixture_failures")
    if not repo.policy.business_enabled:
        raise BusinessError(403, "business_disabled")
    return enqueue(repo._conn, repo.actor.tenant_id, repo.actor.principal_id,
                   "fixture", key, {"fail_first":fail_first})


def job_report(repo, job_id=None, key=None):
    staff(repo)
    where = "j.job_id=%s" if job_id is not None else "j.dedupe_key=%s"
    if job_id is not None:
        try:
            job_id = UUID(str(job_id))
        except ValueError:
            raise BusinessError(404,"job_not_found") from None
    rows = repo._conn.execute(
        f"""SELECT j.*, (SELECT COALESCE(jsonb_agg(to_jsonb(e) ORDER BY e.sequence),'[]'::jsonb)
            FROM voice_business.job_events e WHERE e.tenant_id=j.tenant_id AND e.job_id=j.job_id) AS events,
            o.publish_attempts,o.next_publish_at,o.last_error AS publish_error
            FROM voice_business.jobs j JOIN voice_business.job_outbox o USING(tenant_id,job_id)
            WHERE j.tenant_id=%s AND {where}""",
        (repo.actor.tenant_id, job_id if job_id is not None else key),
    ).fetchall()
    if len(rows) != 1:
        raise BusinessError(404, "job_not_found")
    row = rows[0]
    row.pop("claim_token", None)
    return row


def due_delivery(database, tenant):
    """Reserve one outbox delivery for a bounded interval; broker I/O follows commit."""
    with worker_scope(database, tenant) as conn:
        row = conn.execute(
            """SELECT o.job_id FROM voice_business.job_outbox o
               JOIN voice_business.jobs j USING(tenant_id,job_id)
               WHERE o.tenant_id=%s AND o.next_publish_at<=clock_timestamp()
                 AND ((j.status IN ('queued','retry_wait') AND j.available_at<=clock_timestamp())
                      OR (j.status='running' AND j.lease_until<=clock_timestamp()))
               ORDER BY o.next_publish_at,o.job_id FOR UPDATE OF o SKIP LOCKED LIMIT 1""",
            (tenant,),
        ).fetchone()
        if not row:
            return None
        return conn.execute(
            """UPDATE voice_business.job_outbox SET publish_attempts=publish_attempts+1,
               next_publish_at=clock_timestamp()+%s*interval '1 second'
               WHERE tenant_id=%s AND job_id=%s RETURNING *""",
            (REPUBLISH_SECONDS,tenant,row["job_id"]),
        ).fetchone()


def delivery_result(database, tenant, delivery, success):
    with worker_scope(database,tenant) as conn:
        if success:
            conn.execute(
                """UPDATE voice_business.job_outbox SET last_published_at=clock_timestamp(),last_error=NULL
                   WHERE tenant_id=%s AND job_id=%s AND publish_attempts=%s""",
                (tenant,delivery["job_id"],delivery["publish_attempts"]),
            )
        else:
            delay = min(60, 2**min(delivery["publish_attempts"],6))
            conn.execute(
                """UPDATE voice_business.job_outbox SET last_error='broker_unavailable',
                   next_publish_at=clock_timestamp()+%s*interval '1 second'
                   WHERE tenant_id=%s AND job_id=%s AND publish_attempts=%s AND next_publish_at=%s""",
                (delay,tenant,delivery["job_id"],delivery["publish_attempts"],delivery["next_publish_at"]),
            )


def _notification_terminal(conn, row, status, detail, result=None):
    """Reconcile atomic delivery or close an exhausted, still-queued notification."""
    if row["kind"] != "whatsapp_notification" or status != "failed":
        return status, detail, result
    notification = conn.execute(
        """SELECT notification_id,status,detail FROM voice_business.whatsapp_notifications
           WHERE tenant_id=%s AND notification_id=%s FOR UPDATE""",
        (row["tenant_id"],UUID(row["payload"]["notification_id"])),
    ).fetchone()
    if notification is None:
        return status,detail,result
    if notification["status"]=="simulated_delivered":
        status,detail="succeeded","notification_reconciled"
    elif notification["status"]=="skipped":
        status,detail="skipped",notification["detail"]
    elif notification["status"]=="queued":
        conn.execute(
            """UPDATE voice_business.whatsapp_notifications SET status='failed',detail='delivery_attempts_exhausted'
               WHERE tenant_id=%s AND notification_id=%s""",
            (row["tenant_id"],notification["notification_id"]),
        )
        notification["status"]="failed"
    return status,detail,{"notification_id":str(notification["notification_id"]),
                          "notification_status":notification["status"]}


def claim(database, tenant, job_id, *, lease_seconds=LEASE_SECONDS):
    with worker_scope(database,tenant) as conn:
        row = conn.execute(
            """SELECT *, (available_at<=clock_timestamp()) AS due,
                      (lease_until<=clock_timestamp()) AS expired
               FROM voice_business.jobs WHERE tenant_id=%s AND job_id=%s FOR UPDATE""",
            (tenant,job_id),
        ).fetchone()
        if not row or row["status"] in TERMINAL:
            return None
        if (row["status"]=="running" and not row["expired"]) or (row["status"]!="running" and not row["due"]):
            return None
        if row["attempts"] >= row["max_attempts"]:
            status = "uncertain" if row["kind"]=="missed_callback" else "failed"
            status,detail,result=_notification_terminal(conn,row,status,"lease_exhausted")
            expired = conn.execute(
                """UPDATE voice_business.jobs SET status=%s,sequence=sequence+1,claim_token=NULL,lease_until=NULL,
                   last_error=%s,result=%s,updated_at=clock_timestamp()
                   WHERE tenant_id=%s AND job_id=%s RETURNING *""",
                (status,None if status=="succeeded" else detail,Jsonb(result) if result is not None else None,
                 tenant,job_id)).fetchone()
            _event(conn,expired,detail)
            return None
        claimed = conn.execute(
            """UPDATE voice_business.jobs SET status='running',attempts=attempts+1,sequence=sequence+1,
               claim_token=%s,lease_until=clock_timestamp()+%s*interval '1 second',updated_at=clock_timestamp()
               WHERE tenant_id=%s AND job_id=%s RETURNING *""",(uuid4(),lease_seconds,tenant,job_id)).fetchone()
        _event(conn, claimed, "lease_recovered" if row["status"]=="running" else "claimed")
        return claimed


def finish(database, tenant, job, status, detail, result=None, *, retry=False, uncertain=False):
    with worker_scope(database,tenant) as conn:
        row=conn.execute(
            """SELECT * FROM voice_business.jobs WHERE tenant_id=%s AND job_id=%s
               AND status='running' AND claim_token=%s FOR UPDATE""",
            (tenant,job["job_id"],job["claim_token"]),
        ).fetchone()
        if row is None:
            return False
        if retry:
            status="retry_wait" if row["attempts"]<row["max_attempts"] else ("uncertain" if uncertain else "failed")
        if status not in TERMINAL | {"retry_wait"}:
            raise ValueError("Invalid job outcome")
        status,detail,result=_notification_terminal(conn,row,status,detail,result)
        delay = min(60, 2**row["attempts"]) if status=="retry_wait" else 0
        updated=conn.execute(
            """UPDATE voice_business.jobs SET status=%s,sequence=sequence+1,claim_token=NULL,lease_until=NULL,
               available_at=clock_timestamp()+%s*interval '1 second',result=%s,last_error=%s,updated_at=clock_timestamp()
               WHERE tenant_id=%s AND job_id=%s RETURNING *""",
            (status,delay,Jsonb(result) if result is not None else None,
             None if status=="succeeded" else detail,tenant,row["job_id"]),
        ).fetchone()
        _event(conn,updated,detail)
        if status=="retry_wait":
            conn.execute("UPDATE voice_business.job_outbox SET next_publish_at=%s WHERE tenant_id=%s AND job_id=%s",
                         (updated["available_at"],tenant,row["job_id"]))
        return True
