"""Authenticated, scoped business repositories used by APIs and future tools."""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
import re
from uuid import uuid4

from psycopg import sql

from ..privacy import injection, redact
from .database import Database, set_scope
from .provision import digest_token, valid_id, valid_tenant


class BusinessError(Exception):
    def __init__(self, status: int, code: str):
        self.status = status
        self.code = code
        super().__init__(code)


@dataclass(frozen=True)
class Principal:
    tenant_id: str
    principal_id: str
    role: str
    customer_id: str | None


@dataclass(frozen=True)
class TenantPolicy:
    tenant_id: str
    display_name: str
    kind: str
    business_enabled: bool
    orders_enabled: bool
    refunds_enabled: bool


# Fixed column allowlists prevent internal identity/credential data from being exposed.
RECORDS = {
    "customers": ("customer_id", ("customer_id", "display_name", "created_at")),
    "orders": ("order_id", ("order_id", "customer_id", "status", "amount_minor", "currency", "created_at")),
    "payments": ("payment_id", ("payment_id", "customer_id", "order_id", "status",
                                "amount_minor", "currency", "created_at")),
    "refunds": ("refund_id", ("refund_id", "customer_id", "payment_id", "status",
                            "amount_minor", "currency", "created_at")),
    "tickets": ("ticket_id", ("ticket_id", "customer_id", "subject", "description", "status", "created_at")),
}
TOKEN = re.compile(r"[A-Za-z0-9_-]{43}")
IDEMPOTENCY_KEY = re.compile(r"[A-Za-z0-9._:-]{1,100}")


class ScopedRepository:
    """Private request-scoped repository, created only after database authentication."""

    def __init__(self, conn, actor: Principal, policy: TenantPolicy):
        self._conn = conn
        self.actor = actor
        self.policy = policy

    def _allow(self, resource: str):
        if resource not in RECORDS:
            raise BusinessError(400, "invalid_resource")
        if not self.policy.business_enabled:
            raise BusinessError(403, "business_disabled")
        if ((resource == "orders" and not self.policy.orders_enabled)
                or (resource == "refunds" and not self.policy.refunds_enabled)):
            raise BusinessError(403, "feature_disabled")

    def _customer(self, customer_id: str):
        if not valid_id(customer_id):
            raise BusinessError(400, "invalid_record_id")
        # Return the same absence response for missing and other-customer records.
        if self.actor.role == "customer" and self.actor.customer_id != customer_id:
            raise BusinessError(404, "not_found")
        if self._conn.execute(
            "SELECT 1 FROM voice_business.customers WHERE tenant_id=%s AND customer_id=%s",
            (self.actor.tenant_id, customer_id),
        ).fetchone() is None:
            raise BusinessError(404, "not_found")

    def _select(self, resource: str):
        key, fields = RECORDS[resource]
        return key, sql.SQL(", ").join(map(sql.Identifier, fields)), sql.Identifier("voice_business", resource)

    def get(self, resource: str, record_id: str) -> dict:
        self._allow(resource)
        if not valid_id(record_id):
            raise BusinessError(400, "invalid_record_id")
        key, fields, table = self._select(resource)
        query = sql.SQL("SELECT {} FROM {} WHERE tenant_id=%s AND {}=%s").format(fields, table, sql.Identifier(key))
        values = [self.actor.tenant_id, record_id]
        if self.actor.role == "customer":
            query += sql.SQL(" AND customer_id=%s")
            values.append(self.actor.customer_id)
        result = self._conn.execute(query, values).fetchone()
        if result is None:
            raise BusinessError(404, "not_found")
        return result

    def list(self, resource: str, customer_id: str | None = None,
             *, limit: int = 50, offset: int = 0) -> list[dict]:
        self._allow(resource)
        if type(limit) is not int or type(offset) is not int or not 1 <= limit <= 100 or not 0 <= offset <= 100000:
            raise BusinessError(400, "invalid_pagination")
        if customer_id is not None:
            self._customer(customer_id)
        elif self.actor.role == "customer":
            customer_id = self.actor.customer_id
        key, fields, table = self._select(resource)
        query = sql.SQL("SELECT {} FROM {} WHERE tenant_id=%s").format(fields, table)
        values = [self.actor.tenant_id]
        if customer_id is not None:
            query += sql.SQL(" AND customer_id=%s")
            values.append(customer_id)
        query += sql.SQL(" ORDER BY {} LIMIT %s OFFSET %s").format(sql.Identifier(key))
        return self._conn.execute(query, (*values, limit, offset)).fetchall()

    def policy_catalog(self, model: str, digest: str, *, locale, category, as_of, max_chunks: int) -> list[dict]:
        if not self.policy.business_enabled:
            raise BusinessError(403, "business_disabled")
        rows = self._conn.execute(
            """WITH active AS (
                   SELECT DISTINCT ON (document_id) *
                   FROM voice_business.policy_documents
                   WHERE tenant_id=%s AND effective_from <= %s
                   ORDER BY document_id, version DESC
               )
               SELECT d.document_id,d.version,d.title,d.source,d.locale,d.category,d.audience,
                      d.effective_from,d.effective_until,c.section_id,c.chunk_index,c.heading,c.content,
                      c.start_offset,c.end_offset,c.references_json,e.embedding
               FROM active d
               JOIN voice_business.policy_chunks c USING(tenant_id,document_id,version)
               LEFT JOIN voice_business.policy_embeddings e
                 ON (e.tenant_id,e.document_id,e.version,e.section_id,e.chunk_index) =
                    (c.tenant_id,c.document_id,c.version,c.section_id,c.chunk_index)
                    AND e.model=%s AND e.model_digest=%s
               WHERE (d.effective_until IS NULL OR d.effective_until > %s)
                     AND (%s::text IS NULL OR d.locale=%s)
                     AND (%s::text IS NULL OR d.category=%s)
               ORDER BY d.document_id,d.version,c.section_id,c.chunk_index LIMIT %s""",
            (self.actor.tenant_id, as_of, model, digest, as_of, locale, locale, category, category, max_chunks+1),
        ).fetchall()
        if len(rows) > max_chunks:
            raise BusinessError(409, "policy_catalog_too_large")
        if any(row["embedding"] is None for row in rows):
            raise BusinessError(409, "policy_index_not_ready")
        return rows

    def settings(self) -> TenantPolicy:
        if self.actor.role != "tenant_admin":
            raise BusinessError(403, "forbidden")
        return self.policy

    def update_settings(self, *, business_enabled: bool, orders_enabled: bool,
                        refunds_enabled: bool) -> TenantPolicy:
        self.settings()
        if any(type(value) is not bool for value in (business_enabled, orders_enabled, refunds_enabled)):
            raise BusinessError(422, "invalid_settings")
        row = self._conn.execute(
            """UPDATE voice_business.tenants SET business_enabled=%s,orders_enabled=%s,refunds_enabled=%s
               WHERE tenant_id=%s RETURNING tenant_id,display_name,kind,business_enabled,orders_enabled,refunds_enabled""",
            (business_enabled, orders_enabled, refunds_enabled, self.actor.tenant_id),
        ).fetchone()
        if row is None:
            raise BusinessError(403, "forbidden")
        self.policy = TenantPolicy(**row)
        return self.policy

    def create_ticket(self, customer_id: str, subject: str, description: str, key: str) -> tuple[dict, bool]:
        self._allow("tickets")
        self._customer(customer_id)
        if (not IDEMPOTENCY_KEY.fullmatch(key) or not 1 <= len(subject.strip()) <= 120
                or not 1 <= len(description.strip()) <= 2000):
            raise BusinessError(400, "invalid_ticket")
        if injection(subject) or injection(description):
            raise BusinessError(400, "unsafe_instructions")
        subject, description = redact(subject.strip()), redact(description.strip())
        ticket_id = f"TKT-{uuid4().hex}"
        values = (self.actor.tenant_id, ticket_id, customer_id, self.actor.principal_id, key, subject, description)
        returning = "ticket_id,customer_id,subject,description,status,created_at"
        row = self._conn.execute(
            """INSERT INTO voice_business.tickets
               (tenant_id,ticket_id,customer_id,created_by,idempotency_key,subject,description)
               VALUES (%s,%s,%s,%s,%s,%s,%s)
               ON CONFLICT (tenant_id,created_by,idempotency_key) DO NOTHING
               RETURNING """ + returning, values,
        ).fetchone()
        if row:
            return row, True
        # READ COMMITTED sees the winning transaction after a concurrent conflict.
        row = self.reconcile_ticket(customer_id, subject, description, key)
        if row is None:
            raise BusinessError(409, "idempotency_conflict")
        return row, False

    def reconcile_ticket(self, customer_id: str, subject: str, description: str, key: str) -> dict | None:
        self._allow("tickets")
        self._customer(customer_id)
        returning = "ticket_id,customer_id,subject,description,status,created_at"
        row = self._conn.execute(
            f"""SELECT {returning} FROM voice_business.tickets
                WHERE tenant_id=%s AND created_by=%s AND idempotency_key=%s""",
            (self.actor.tenant_id, self.actor.principal_id, key),
        ).fetchone()
        if row is not None and (row["customer_id"], row["subject"], row["description"]) != (
            customer_id, redact(subject.strip()), redact(description.strip())
        ):
            raise BusinessError(409, "idempotency_conflict")
        return row


class BusinessService:
    def __init__(self, database: Database):
        self.database = database

    @contextmanager
    def authenticated(self, tenant_id: str, token: str):
        if not valid_tenant(tenant_id) or not isinstance(token, str) or not TOKEN.fullmatch(token):
            raise BusinessError(401, "unauthorized")
        with self.database.transaction() as conn:
            # A caller-supplied tenant slug only narrows token lookup. The server
            # resolves role and ownership from a tenant-bound, active principal.
            set_scope(conn, tenant_id)
            identity = conn.execute(
                """SELECT tenant_id,principal_id,role,customer_id FROM voice_business.principals
                   WHERE tenant_id=%s AND token_digest=%s AND active""",
                (tenant_id, digest_token(token)),
            ).fetchone()
            if identity is None:
                raise BusinessError(401, "unauthorized")
            actor = Principal(**identity)
            set_scope(conn, actor.tenant_id, actor.role, actor.customer_id or "", actor.principal_id)
            policy = conn.execute(
                """SELECT tenant_id,display_name,kind,business_enabled,orders_enabled,refunds_enabled
                   FROM voice_business.tenants WHERE tenant_id=%s""",
                (actor.tenant_id,),
            ).fetchone()
            if policy is None:
                raise BusinessError(401, "unauthorized")
            yield ScopedRepository(conn, actor, TenantPolicy(**policy))
