CREATE TABLE IF NOT EXISTS voice_business.operation_policies (
    tenant_id text PRIMARY KEY REFERENCES voice_business.tenants(tenant_id),
    enabled boolean NOT NULL DEFAULT true,
    call_daily_limit integer NOT NULL DEFAULT 50 CHECK (call_daily_limit BETWEEN 0 AND 10000),
    message_daily_limit integer NOT NULL DEFAULT 50 CHECK (message_daily_limit BETWEEN 0 AND 10000),
    updated_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
INSERT INTO voice_business.operation_policies(tenant_id)
SELECT tenant_id FROM voice_business.tenants ON CONFLICT DO NOTHING;

CREATE TABLE IF NOT EXISTS voice_business.operation_reservations (
    tenant_id text NOT NULL,
    channel text NOT NULL CHECK (channel IN ('sip_local','whatsapp_simulated')),
    operation_id uuid NOT NULL,
    principal_id text NOT NULL,
    estimated_external_usd numeric(12,6) NOT NULL DEFAULT 0 CHECK (estimated_external_usd=0),
    actual_external_usd numeric(12,6) NOT NULL DEFAULT 0 CHECK (actual_external_usd=0),
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (tenant_id,channel,operation_id),
    FOREIGN KEY (tenant_id,principal_id) REFERENCES voice_business.principals(tenant_id,principal_id)
);
CREATE INDEX IF NOT EXISTS operation_reservation_daily ON voice_business.operation_reservations(tenant_id,channel,created_at);

CREATE TABLE IF NOT EXISTS voice_business.billable_quotes (
    tenant_id text NOT NULL,
    quote_id uuid NOT NULL,
    principal_id text NOT NULL,
    channel text NOT NULL CHECK (channel IN ('pstn','whatsapp')),
    destination text NOT NULL CHECK (length(destination) BETWEEN 1 AND 64),
    max_seconds integer NOT NULL CHECK (max_seconds BETWEEN 0 AND 180),
    estimate_usd numeric(12,6) NOT NULL CHECK (estimate_usd>0),
    fingerprint text NOT NULL CHECK (fingerprint ~ '^[0-9a-f]{64}$'),
    expires_at timestamptz NOT NULL,
    decision text NOT NULL CHECK (decision IN ('pending','approved','rejected')),
    decided_by text,
    decided_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (tenant_id,quote_id),
    FOREIGN KEY (tenant_id,principal_id) REFERENCES voice_business.principals(tenant_id,principal_id),
    FOREIGN KEY (tenant_id,decided_by) REFERENCES voice_business.principals(tenant_id,principal_id),
    CHECK ((decision='pending')=(decided_at IS NULL AND decided_by IS NULL))
);

CREATE TABLE IF NOT EXISTS voice_business.whatsapp_consents (
    tenant_id text NOT NULL,
    customer_id text NOT NULL,
    recipient text NOT NULL CHECK (recipient ~ '^demo-[a-z0-9-]{1,40}$'),
    enabled boolean NOT NULL,
    granted_by text NOT NULL,
    expires_at timestamptz NOT NULL,
    updated_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (tenant_id,customer_id),
    FOREIGN KEY (tenant_id,customer_id) REFERENCES voice_business.customers(tenant_id,customer_id),
    FOREIGN KEY (tenant_id,granted_by) REFERENCES voice_business.principals(tenant_id,principal_id)
);
CREATE TABLE IF NOT EXISTS voice_business.whatsapp_notifications (
    tenant_id text NOT NULL,
    notification_id uuid NOT NULL,
    principal_id text NOT NULL,
    request_id text NOT NULL CHECK (request_id ~ '^[A-Za-z0-9._:-]{1,100}$'),
    request_sha256 text NOT NULL CHECK (request_sha256 ~ '^[0-9a-f]{64}$'),
    customer_id text NOT NULL,
    ticket_id text NOT NULL,
    recipient text NOT NULL CHECK (recipient ~ '^demo-[a-z0-9-]{1,40}$'),
    template text NOT NULL CHECK (template IN ('ticket_confirmation','ticket_followup')),
    ticket_status text NOT NULL CHECK (ticket_status IN ('open','in_progress','closed')),
    body text NOT NULL CHECK (length(body) BETWEEN 1 AND 400),
    status text NOT NULL CHECK (status IN ('queued','simulated_delivered','skipped','failed')),
    detail text,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    delivered_at timestamptz,
    PRIMARY KEY (tenant_id,notification_id),
    UNIQUE (tenant_id,principal_id,request_id),
    FOREIGN KEY (tenant_id,ticket_id) REFERENCES voice_business.tickets(tenant_id,ticket_id),
    FOREIGN KEY (tenant_id,customer_id) REFERENCES voice_business.customers(tenant_id,customer_id),
    FOREIGN KEY (tenant_id,principal_id) REFERENCES voice_business.principals(tenant_id,principal_id),
    CHECK ((status='simulated_delivered')=(delivered_at IS NOT NULL))
);
CREATE UNIQUE INDEX IF NOT EXISTS whatsapp_one_confirmation ON voice_business.whatsapp_notifications(tenant_id,ticket_id)
WHERE template='ticket_confirmation' AND status IN ('queued','simulated_delivered');
ALTER TABLE voice_business.jobs DROP CONSTRAINT IF EXISTS jobs_kind_check;
ALTER TABLE voice_business.jobs ADD CONSTRAINT jobs_kind_check CHECK (kind IN ('fixture','missed_callback','whatsapp_notification'));

ALTER TABLE voice_business.whatsapp_notifications DROP CONSTRAINT IF EXISTS whatsapp_notifications_status_check;
ALTER TABLE voice_business.whatsapp_notifications ADD CONSTRAINT whatsapp_notifications_status_check
    CHECK (status IN ('queued','simulated_delivered','skipped','failed'));
UPDATE voice_business.whatsapp_notifications n SET status='failed',detail='delivery_attempts_exhausted'
FROM voice_business.jobs j WHERE j.tenant_id=n.tenant_id AND j.kind='whatsapp_notification'
AND j.dedupe_key='whatsapp-'||n.notification_id::text AND j.status='failed' AND n.status='queued';
