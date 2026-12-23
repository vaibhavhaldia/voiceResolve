CREATE TABLE IF NOT EXISTS voice_business.callback_consents (
    tenant_id text NOT NULL,
    destination text NOT NULL CHECK (destination ~ '^[0-9]{1,15}$'),
    granted_by text NOT NULL,
    enabled boolean NOT NULL,
    expires_at timestamptz NOT NULL,
    updated_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (tenant_id,destination),
    FOREIGN KEY (tenant_id,granted_by) REFERENCES voice_business.principals(tenant_id,principal_id)
);
CREATE TABLE IF NOT EXISTS voice_business.missed_calls (
    tenant_id text NOT NULL REFERENCES voice_business.tenants(tenant_id),
    inbound_call_id uuid NOT NULL,
    destination text NOT NULL CHECK (destination ~ '^[0-9]{1,15}$'),
    reason text NOT NULL CHECK (reason IN ('no_answer','busy','abandoned')),
    verified_destination boolean NOT NULL,
    eligibility text NOT NULL,
    occurred_at timestamptz NOT NULL,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (tenant_id,inbound_call_id)
);
CREATE TABLE IF NOT EXISTS voice_business.missed_webhook_receipts (
    tenant_id text NOT NULL,
    event_id text NOT NULL CHECK (event_id ~ '^[A-Za-z0-9._:-]{1,100}$'),
    inbound_call_id uuid NOT NULL,
    key_id text NOT NULL,
    body_sha256 text NOT NULL CHECK (body_sha256 ~ '^[0-9a-f]{64}$'),
    signed_at timestamptz NOT NULL,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (tenant_id,event_id),
    FOREIGN KEY (tenant_id,inbound_call_id) REFERENCES voice_business.missed_calls(tenant_id,inbound_call_id)
);
CREATE TABLE IF NOT EXISTS voice_business.jobs (
    tenant_id text NOT NULL,
    job_id uuid NOT NULL,
    principal_id text NOT NULL,
    kind text NOT NULL CHECK (kind IN ('fixture','missed_callback')),
    dedupe_key text NOT NULL CHECK (dedupe_key ~ '^[A-Za-z0-9._:-]{1,100}$'),
    payload jsonb NOT NULL CHECK (jsonb_typeof(payload)='object' AND octet_length(payload::text)<=2048),
    status text NOT NULL CHECK (status IN ('queued','running','retry_wait','succeeded','failed','skipped','uncertain')),
    attempts integer NOT NULL DEFAULT 0 CHECK (attempts>=0),
    max_attempts integer NOT NULL CHECK (max_attempts BETWEEN 1 AND 5),
    sequence integer NOT NULL CHECK (sequence>=1),
    available_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    lease_until timestamptz,
    claim_token uuid,
    result jsonb,
    last_error text,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    updated_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (tenant_id,job_id),
    UNIQUE (tenant_id,kind,dedupe_key),
    FOREIGN KEY (tenant_id,principal_id) REFERENCES voice_business.principals(tenant_id,principal_id),
    CHECK (attempts<=max_attempts),
    CHECK ((status='running')=(lease_until IS NOT NULL AND claim_token IS NOT NULL))
);
CREATE INDEX IF NOT EXISTS jobs_available ON voice_business.jobs (tenant_id,status,available_at);
CREATE TABLE IF NOT EXISTS voice_business.job_outbox (
    tenant_id text NOT NULL,
    job_id uuid NOT NULL,
    next_publish_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    publish_attempts integer NOT NULL DEFAULT 0 CHECK (publish_attempts>=0),
    last_published_at timestamptz,
    last_error text,
    PRIMARY KEY (tenant_id,job_id),
    FOREIGN KEY (tenant_id,job_id) REFERENCES voice_business.jobs(tenant_id,job_id)
);
CREATE TABLE IF NOT EXISTS voice_business.job_events (
    tenant_id text NOT NULL,
    job_id uuid NOT NULL,
    sequence integer NOT NULL,
    status text NOT NULL,
    attempt integer NOT NULL,
    detail text NOT NULL CHECK (detail ~ '^[a-z0-9_:-]{1,80}$'),
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (tenant_id,job_id,sequence),
    FOREIGN KEY (tenant_id,job_id) REFERENCES voice_business.jobs(tenant_id,job_id)
);
