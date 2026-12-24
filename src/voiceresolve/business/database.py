"""PostgreSQL schema and transaction-scoped tenant/identity isolation."""

import os
from contextlib import contextmanager
from importlib.resources import files

import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from psycopg.rows import dict_row

SCHEMA = "voice_business"
APP_ROLE = "vr_business_app"
SCHEMA_VERSION = 11
TENANT_TABLES = ("tenants", "principals")
CUSTOMER_TABLES = ("customers", "orders", "payments", "refunds", "tickets")
POLICY_TABLES = ("policy_documents", "policy_chunks", "policy_embeddings")
TABLES = TENANT_TABLES + CUSTOMER_TABLES + POLICY_TABLES + ("workflow_checkpoints", "provider_access", "provider_usage_events",
                                               "telephony_calls", "telephony_call_events", "telephony_webhook_events",
                                               "callback_consents", "missed_calls", "missed_webhook_receipts",
                                               "jobs", "job_outbox", "job_events", "telephony_handoffs",
                                               "telephony_recordings", "telephony_recording_events", "operation_policies",
                                               "operation_reservations", "billable_quotes", "whatsapp_consents",
                                               "whatsapp_notifications", "mobile_voice_history", "byok_settings")


def local_dsn(value: str) -> str:
    """Require an explicit loopback TCP or local Unix socket destination."""
    if os.environ.get("PGHOSTADDR") or os.environ.get("PGSERVICE"):
        raise ValueError("Unset ambient PGHOSTADDR and PGSERVICE for the local business database")
    if not value.strip():
        raise ValueError("Configure the business database DSN")
    try:
        params = conninfo_to_dict(value)
    except psycopg.Error:
        raise ValueError("Invalid business database DSN") from None
    host = params.get("host", "")
    if (not params.get("dbname") or not params.get("user")
            or not (host in ("localhost", "127.0.0.1", "::1") or host.startswith("/"))
            or "," in host or any(key in params for key in ("hostaddr", "service", "servicefile", "options"))):
        raise ValueError("Business database must use an explicit local host, database and user")
    if host == "localhost":
        params["host"] = "127.0.0.1"
    params["connect_timeout"] = "5"
    return make_conninfo(**params)


def connect(dsn: str):
    # Explicitly bound the connection profile. Query errors may contain data;
    # API and CLI boundaries expose only sanitized error messages.
    return psycopg.connect(local_dsn(dsn), row_factory=dict_row)


def set_scope(conn, tenant_id: str, role: str = "", customer_id: str = "", principal_id: str = ""):
    conn.execute(
        "SELECT set_config('vr.tenant_id', %s, true), set_config('vr.role', %s, true), "
        "set_config('vr.customer_id', %s, true), set_config('vr.principal_id', %s, true)",
        (tenant_id, role, customer_id, principal_id),
    )


def _check_role(conn, name: str):
    role = conn.execute(
        """SELECT oid, rolsuper, rolcreaterole, rolcreatedb, rolreplication,
                  rolbypassrls, rolcanlogin, rolinherit,
                  EXISTS(SELECT 1 FROM pg_auth_members WHERE member = pg_roles.oid) AS has_membership
           FROM pg_roles WHERE rolname = %s""", (name,),
    ).fetchone()
    if (role is None or not role["rolcanlogin"] or role["rolinherit"] or any(
        role[key] for key in ("rolsuper", "rolcreaterole", "rolcreatedb", "rolreplication",
                              "rolbypassrls", "has_membership")
    )):
        raise ValueError("Business runtime role must be a restricted, non-inheriting login")
    return role


def migrate(admin_dsn: str) -> None:
    """Initialize or migrate the business schema and its restricted application role."""
    with connect(admin_dsn) as conn:
        conn.execute("SELECT pg_advisory_xact_lock(781912301)")
        conn.execute("CREATE SCHEMA IF NOT EXISTS voice_business")
        conn.execute("REVOKE ALL ON SCHEMA voice_business FROM PUBLIC")
        conn.execute("""CREATE TABLE IF NOT EXISTS voice_business.schema_version
                        (singleton boolean PRIMARY KEY CHECK (singleton), version integer NOT NULL)""")
        version = conn.execute("SELECT version FROM voice_business.schema_version").fetchone()
        if version and version["version"] not in (1, 2, 3, 4, 5, 6, 7, 8, 9, 10, SCHEMA_VERSION):
            raise ValueError("Unsupported business database schema version")
        if conn.execute("SELECT 1 FROM pg_roles WHERE rolname=%s", (APP_ROLE,)).fetchone() is None:
            conn.execute(sql.SQL("CREATE ROLE {} LOGIN NOINHERIT NOSUPERUSER NOCREATEDB NOCREATEROLE "
                                 "NOREPLICATION NOBYPASSRLS").format(sql.Identifier(APP_ROLE)))
        _check_role(conn, APP_ROLE)
        conn.execute(files("voiceresolve.business").joinpath("schema.sql").read_text(encoding="utf-8"))
        conn.execute(files("voiceresolve.business").joinpath("policy_schema.sql").read_text(encoding="utf-8"))
        conn.execute(files("voiceresolve.business").joinpath("workflow_schema.sql").read_text(encoding="utf-8"))
        conn.execute(files("voiceresolve.business").joinpath("provider_schema.sql").read_text(encoding="utf-8"))
        conn.execute(files("voiceresolve.business").joinpath("telephony_schema.sql").read_text(encoding="utf-8"))
        conn.execute(files("voiceresolve.business").joinpath("jobs_schema.sql").read_text(encoding="utf-8"))
        conn.execute(files("voiceresolve.business").joinpath("call_services_schema.sql").read_text(encoding="utf-8"))
        conn.execute(files("voiceresolve.business").joinpath("messaging_schema.sql").read_text(encoding="utf-8"))
        conn.execute(files("voiceresolve.business").joinpath("mobile_history_schema.sql").read_text(encoding="utf-8"))
        conn.execute(files("voiceresolve.business").joinpath("byok_schema.sql").read_text(encoding="utf-8"))
        role = sql.Identifier(APP_ROLE)
        conn.execute(sql.SQL("REVOKE ALL ON ALL TABLES IN SCHEMA voice_business FROM PUBLIC, {}").format(role))
        conn.execute(sql.SQL("GRANT USAGE ON SCHEMA voice_business TO {}").format(role))

        tenant_condition = "tenant_id = current_setting('vr.tenant_id', true)"
        customer_condition = (" AND (current_setting('vr.role', true) IN ('tenant_admin','support_agent') "
                              "OR customer_id = nullif(current_setting('vr.customer_id', true), ''))")
        for table in TABLES:
            name = sql.Identifier(SCHEMA, table)
            conn.execute(sql.SQL("ALTER TABLE {} ENABLE ROW LEVEL SECURITY").format(name))
            conn.execute(sql.SQL("ALTER TABLE {} FORCE ROW LEVEL SECURITY").format(name))
            conn.execute(sql.SQL("DROP POLICY IF EXISTS tenant_scope ON {}").format(name))
            condition = tenant_condition + (customer_condition if table in CUSTOMER_TABLES else "")
            if table in ("workflow_checkpoints", "mobile_voice_history"):
                condition += " AND principal_id = current_setting('vr.principal_id', true)"
            elif table == "byok_settings":
                condition += " AND current_setting('vr.role', true) = 'tenant_admin'"
            elif table == "provider_usage_events":
                condition += (" AND (principal_id = current_setting('vr.principal_id', true)"
                              " OR current_setting('vr.role', true) = 'tenant_admin')")
            elif table == "telephony_calls":
                condition += (" AND (current_setting('vr.role', true) IN ('tenant_admin','telephony_webhook')"
                              " OR (current_setting('vr.role', true) = 'support_agent'"
                              " AND principal_id = current_setting('vr.principal_id', true)))")
            elif table == "telephony_call_events":
                condition += (" AND EXISTS (SELECT 1 FROM voice_business.telephony_calls c"
                              " WHERE c.tenant_id=telephony_call_events.tenant_id"
                              " AND c.call_id=telephony_call_events.call_id)")
            elif table == "telephony_webhook_events":
                condition += " AND current_setting('vr.role', true) IN ('tenant_admin','telephony_webhook')"
            elif table in ("callback_consents", "missed_calls", "missed_webhook_receipts", "jobs",
                           "job_outbox", "job_events"):
                condition += (" AND current_setting('vr.role', true) IN "
                              "('tenant_admin','support_agent','telephony_webhook','telephony_worker')")
            elif table == "telephony_handoffs":
                condition += " AND current_setting('vr.role', true) IN ('tenant_admin','support_agent')"
            elif table in ("telephony_recordings", "telephony_recording_events"):
                condition += (" AND current_setting('vr.role', true) IN ('tenant_admin','support_agent')"
                              " AND EXISTS (SELECT 1 FROM voice_business.telephony_calls c"
                              f" WHERE c.tenant_id={table}.tenant_id AND c.call_id={table}.call_id)")
            elif table == "operation_policies":
                condition += " AND current_setting('vr.role', true) IN ('tenant_admin','support_agent','telephony_webhook')"
            elif table == "whatsapp_notifications":
                condition += " AND current_setting('vr.role', true) IN ('tenant_admin','support_agent','telephony_worker')"
            elif table in ("operation_reservations", "billable_quotes", "whatsapp_consents"):
                condition += " AND current_setting('vr.role', true) IN ('tenant_admin','support_agent')"
            elif table == "policy_documents":
                condition += (" AND (current_setting('vr.role', true) IN ('tenant_admin','support_agent')"
                              " OR (current_setting('vr.role', true) = 'customer' AND audience = 'customer'))")
            elif table in POLICY_TABLES:
                # The parent table's RLS determines audience eligibility, even on direct chunk/vector queries.
                condition += (f" AND EXISTS (SELECT 1 FROM voice_business.policy_documents d"
                              f" WHERE d.tenant_id = {table}.tenant_id AND d.document_id = {table}.document_id"
                              f" AND d.version = {table}.version)")
            # Static policy fragments; tenant and customer identity values are set with bound parameters.
            conn.execute(sql.SQL("CREATE POLICY tenant_scope ON {} USING ({}) WITH CHECK ({})").format(
                name, sql.SQL(condition), sql.SQL(condition)))
            conn.execute(sql.SQL("GRANT SELECT ON {} TO {}").format(name, role))
        conn.execute("DROP POLICY IF EXISTS tenant_admin_update ON voice_business.tenants")
        conn.execute("""CREATE POLICY tenant_admin_update ON voice_business.tenants AS RESTRICTIVE
                        FOR UPDATE TO vr_business_app USING (current_setting('vr.role', true)='tenant_admin')
                        WITH CHECK (current_setting('vr.role', true)='tenant_admin')""")
        conn.execute(sql.SQL("GRANT UPDATE (business_enabled,orders_enabled,refunds_enabled) "
                             "ON voice_business.tenants TO {}").format(role))
        # Separate insert policy restricts application-created tickets to the authenticated actor.
        conn.execute("DROP POLICY IF EXISTS ticket_actor ON voice_business.tickets")
        conn.execute("""CREATE POLICY ticket_actor ON voice_business.tickets AS RESTRICTIVE
                        FOR INSERT TO vr_business_app
                        WITH CHECK (created_by = current_setting('vr.principal_id', true) AND status = 'open')""")
        conn.execute("DROP POLICY IF EXISTS provider_usage_actor ON voice_business.provider_usage_events")
        conn.execute("""CREATE POLICY provider_usage_actor ON voice_business.provider_usage_events AS RESTRICTIVE
                        FOR INSERT TO vr_business_app
                        WITH CHECK (principal_id = current_setting('vr.principal_id', true))""")
        conn.execute(sql.SQL("GRANT INSERT ON voice_business.tickets, voice_business.workflow_checkpoints, "
                             "voice_business.provider_usage_events TO {}").format(role))
        conn.execute("DROP POLICY IF EXISTS telephony_call_creator ON voice_business.telephony_calls")
        conn.execute("""CREATE POLICY telephony_call_creator ON voice_business.telephony_calls AS RESTRICTIVE
                        FOR INSERT TO vr_business_app WITH CHECK
                        (current_setting('vr.role', true) IN ('tenant_admin','support_agent')
                         AND principal_id=current_setting('vr.principal_id', true)
                         AND status='dialing' AND sequence=1)""")
        conn.execute("DROP POLICY IF EXISTS telephony_event_actor ON voice_business.telephony_call_events")
        conn.execute("""CREATE POLICY telephony_event_actor ON voice_business.telephony_call_events AS RESTRICTIVE
                        FOR INSERT TO vr_business_app WITH CHECK
                        ((source='webhook' AND current_setting('vr.role', true)='telephony_webhook')
                         OR (source IN ('outbound','operator') AND current_setting('vr.role', true)
                             IN ('tenant_admin','support_agent')))""")
        conn.execute("DROP POLICY IF EXISTS telephony_webhook_actor ON voice_business.telephony_webhook_events")
        conn.execute("""CREATE POLICY telephony_webhook_actor ON voice_business.telephony_webhook_events AS RESTRICTIVE
                        FOR INSERT TO vr_business_app WITH CHECK
                        (current_setting('vr.role', true)='telephony_webhook')""")
        conn.execute(sql.SQL("GRANT INSERT ON voice_business.telephony_calls, voice_business.telephony_call_events, "
                             "voice_business.telephony_webhook_events TO {}").format(role))
        conn.execute(sql.SQL("GRANT UPDATE (status,sequence,updated_at,ended_at) ON voice_business.telephony_calls "
                             "TO {}").format(role))
        # Internal job roles are entered only through authenticated worker/operator or signed webhook paths.
        restrictions = {
            "callback_consents": ("current_setting('vr.role', true)='tenant_admin'"
                                  " AND granted_by=current_setting('vr.principal_id', true)"),
            "missed_calls": "current_setting('vr.role', true)='telephony_webhook'",
            "missed_webhook_receipts": "current_setting('vr.role', true)='telephony_webhook'",
            "jobs": ("(kind IN ('fixture','whatsapp_notification') AND current_setting('vr.role', true) IN ('tenant_admin','support_agent')"
                     " AND principal_id=current_setting('vr.principal_id', true))"
                     " OR (kind='missed_callback' AND current_setting('vr.role', true)='telephony_webhook')"),
            "job_outbox": "current_setting('vr.role', true) IN ('tenant_admin','support_agent','telephony_webhook')",
            "job_events": "current_setting('vr.role', true) IN ('tenant_admin','support_agent','telephony_webhook','telephony_worker')",
        }
        for table, check in restrictions.items():
            name = sql.Identifier(SCHEMA, table)
            conn.execute(sql.SQL("DROP POLICY IF EXISTS job_insert ON {}").format(name))
            conn.execute(sql.SQL("CREATE POLICY job_insert ON {} AS RESTRICTIVE FOR INSERT TO vr_business_app "
                                 "WITH CHECK ({})").format(name, sql.SQL(check)))
            conn.execute(sql.SQL("GRANT INSERT ON {} TO {}").format(name, role))
        for table, check in {
            "callback_consents": "current_setting('vr.role', true)='tenant_admin'",
            "jobs": "current_setting('vr.role', true)='telephony_worker'",
            "job_outbox": "current_setting('vr.role', true)='telephony_worker'",
        }.items():
            name = sql.Identifier(SCHEMA, table)
            conn.execute(sql.SQL("DROP POLICY IF EXISTS job_update ON {}").format(name))
            conn.execute(sql.SQL("CREATE POLICY job_update ON {} AS RESTRICTIVE FOR UPDATE TO vr_business_app "
                                 "USING ({}) WITH CHECK ({})").format(name, sql.SQL(check), sql.SQL(check)))
        conn.execute(sql.SQL("GRANT UPDATE (granted_by,enabled,expires_at,updated_at) "
                             "ON voice_business.callback_consents TO {}").format(role))
        conn.execute(sql.SQL("GRANT UPDATE (status,attempts,sequence,available_at,lease_until,claim_token,result,last_error,updated_at) "
                             "ON voice_business.jobs TO {}").format(role))
        conn.execute(sql.SQL("GRANT UPDATE (next_publish_at,publish_attempts,last_published_at,last_error) "
                             "ON voice_business.job_outbox TO {}").format(role))
        for table, check in {
            "telephony_handoffs": ("requested_by=current_setting('vr.principal_id',true) AND status='queued'"
                                   " AND EXISTS (SELECT 1 FROM voice_business.telephony_calls c"
                                   " WHERE c.tenant_id=telephony_handoffs.tenant_id"
                                   " AND c.call_id=telephony_handoffs.call_id)"),
            "telephony_recordings": "consented_by=current_setting('vr.principal_id',true) AND state='pending'",
            "telephony_recording_events": "principal_id=current_setting('vr.principal_id',true)",
        }.items():
            name = sql.Identifier(SCHEMA, table)
            conn.execute(sql.SQL("DROP POLICY IF EXISTS call_service_insert ON {}").format(name))
            conn.execute(sql.SQL("CREATE POLICY call_service_insert ON {} AS RESTRICTIVE FOR INSERT TO vr_business_app"
                                 " WITH CHECK ({})").format(name, sql.SQL(check)))
            conn.execute(sql.SQL("GRANT INSERT ON {} TO {}").format(name, role))
        conn.execute(sql.SQL("GRANT UPDATE (status,accepted_by,accepted_at,resolved_by,resolved_at)"
                             " ON voice_business.telephony_handoffs TO {}").format(role))
        conn.execute(sql.SQL("GRANT UPDATE (state,pcm,frames,pcm_sha256,recorded_at,revoked_at)"
                             " ON voice_business.telephony_recordings TO {}").format(role))
        for table, check in {
            "operation_reservations": "principal_id=current_setting('vr.principal_id',true)",
            "billable_quotes": "principal_id=current_setting('vr.principal_id',true) AND decision='pending'",
            "whatsapp_consents": "current_setting('vr.role',true)='tenant_admin' AND granted_by=current_setting('vr.principal_id',true)",
            "whatsapp_notifications": "principal_id=current_setting('vr.principal_id',true) AND status='queued'",
        }.items():
            name = sql.Identifier(SCHEMA, table)
            conn.execute(sql.SQL("DROP POLICY IF EXISTS operation_insert ON {}").format(name))
            conn.execute(sql.SQL("CREATE POLICY operation_insert ON {} AS RESTRICTIVE FOR INSERT TO vr_business_app"
                                 " WITH CHECK ({})").format(name, sql.SQL(check)))
            conn.execute(sql.SQL("GRANT INSERT ON {} TO {}").format(name, role))
        for table in ("operation_policies", "billable_quotes", "whatsapp_consents"):
            name = sql.Identifier(SCHEMA, table)
            conn.execute(sql.SQL("DROP POLICY IF EXISTS operation_admin_update ON {}").format(name))
            conn.execute(sql.SQL("CREATE POLICY operation_admin_update ON {} AS RESTRICTIVE FOR UPDATE TO vr_business_app"
                                 " USING (current_setting('vr.role',true)='tenant_admin')"
                                 " WITH CHECK (current_setting('vr.role',true)='tenant_admin')").format(name))
        conn.execute(sql.SQL("GRANT UPDATE (enabled,call_daily_limit,message_daily_limit,updated_at)"
                             " ON voice_business.operation_policies TO {}").format(role))
        conn.execute(sql.SQL("GRANT UPDATE (decision,decided_by,decided_at) ON voice_business.billable_quotes TO {}").format(role))
        conn.execute(sql.SQL("GRANT UPDATE (recipient,enabled,granted_by,expires_at,updated_at)"
                             " ON voice_business.whatsapp_consents TO {}").format(role))
        conn.execute(sql.SQL("GRANT UPDATE (status,detail,delivered_at) ON voice_business.whatsapp_notifications TO {}").format(role))
        conn.execute(sql.SQL("GRANT INSERT ON voice_business.mobile_voice_history TO {}").format(role))
        conn.execute(sql.SQL("GRANT INSERT, UPDATE, DELETE ON voice_business.byok_settings TO {}").format(role))
        conn.execute("INSERT INTO voice_business.schema_version VALUES (true, %s) ON CONFLICT (singleton) DO UPDATE SET version=EXCLUDED.version",
                     (SCHEMA_VERSION,))


class Database:
    """Runtime connections must use the limited app role and enforced RLS."""

    def __init__(self, dsn: str):
        self.dsn = local_dsn(dsn)

    @classmethod
    def from_env(cls):
        return cls(os.environ.get("VOICE_BUSINESS_DSN", ""))

    @contextmanager
    def transaction(self):
        with connect(self.dsn) as conn:
            users = conn.execute("SELECT current_user AS username, session_user AS login").fetchone()
            if users["username"] != APP_ROLE or users["login"] != APP_ROLE:
                raise ValueError("Business API requires the restricted runtime role")
            role = _check_role(conn, APP_ROLE)
            rows = conn.execute(
                """SELECT c.relname, c.relrowsecurity, c.relforcerowsecurity,
                          c.relowner = %s AS app_owns
                   FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
                   WHERE n.nspname=%s AND c.relname=ANY(%s)""",
                (role["oid"], SCHEMA, list(TABLES)),
            ).fetchall()
            if len(rows) != len(TABLES) or any(
                not row["relrowsecurity"] or not row["relforcerowsecurity"] or row["app_owns"]
                for row in rows
            ):
                raise ValueError("Business schema is missing or row-level security is not enforced")
            conn.execute("SET LOCAL statement_timeout = '5s'")
            conn.execute("SET LOCAL lock_timeout = '3s'")
            yield conn

    def check(self):
        with self.transaction():
            pass
