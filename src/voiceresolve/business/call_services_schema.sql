CREATE TABLE IF NOT EXISTS voice_business.telephony_handoffs (
    tenant_id text NOT NULL,
    handoff_id uuid NOT NULL,
    call_id uuid NOT NULL,
    requested_by text NOT NULL,
    session_id text NOT NULL CHECK (length(session_id) BETWEEN 1 AND 64),
    turn_id uuid NOT NULL,
    summary jsonb NOT NULL CHECK (jsonb_typeof(summary)='object' AND octet_length(summary::text)<=2048),
    status text NOT NULL CHECK (status IN ('queued','accepted','resolved')),
    accepted_by text,
    accepted_at timestamptz,
    resolved_by text,
    resolved_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (tenant_id,handoff_id),
    UNIQUE (tenant_id,call_id),
    FOREIGN KEY (tenant_id,call_id) REFERENCES voice_business.telephony_calls(tenant_id,call_id),
    FOREIGN KEY (tenant_id,requested_by) REFERENCES voice_business.principals(tenant_id,principal_id),
    FOREIGN KEY (tenant_id,accepted_by) REFERENCES voice_business.principals(tenant_id,principal_id),
    FOREIGN KEY (tenant_id,resolved_by) REFERENCES voice_business.principals(tenant_id,principal_id),
    CHECK ((status IN ('accepted','resolved'))=(accepted_by IS NOT NULL AND accepted_at IS NOT NULL)),
    CHECK ((status='resolved')=(resolved_by IS NOT NULL AND resolved_at IS NOT NULL))
);
CREATE INDEX IF NOT EXISTS telephony_handoff_queue ON voice_business.telephony_handoffs(tenant_id,status,created_at);

CREATE TABLE IF NOT EXISTS voice_business.telephony_recordings (
    tenant_id text NOT NULL,
    call_id uuid NOT NULL,
    consented_by text NOT NULL,
    consent_source text NOT NULL CHECK (consent_source='explicit_local_simulation'),
    consented_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    expires_at timestamptz NOT NULL,
    retention_days integer NOT NULL CHECK (retention_days BETWEEN 1 AND 30),
    state text NOT NULL CHECK (state IN ('pending','available','revoked','expired')),
    pcm bytea CHECK (pcm IS NULL OR (octet_length(pcm) BETWEEN 4 AND 5760000 AND octet_length(pcm)%4=0)),
    frames integer CHECK (frames>0 AND frames<=1440000),
    pcm_sha256 text CHECK (pcm_sha256 ~ '^[0-9a-f]{64}$'),
    recorded_at timestamptz,
    revoked_at timestamptz,
    PRIMARY KEY (tenant_id,call_id),
    FOREIGN KEY (tenant_id,call_id) REFERENCES voice_business.telephony_calls(tenant_id,call_id),
    FOREIGN KEY (tenant_id,consented_by) REFERENCES voice_business.principals(tenant_id,principal_id),
    CHECK ((state='available')=(pcm IS NOT NULL)),
    CHECK (pcm IS NULL OR (frames=octet_length(pcm)/4 AND pcm_sha256 IS NOT NULL AND recorded_at IS NOT NULL))
);
CREATE INDEX IF NOT EXISTS telephony_recording_expiry ON voice_business.telephony_recordings(tenant_id,expires_at);

CREATE TABLE IF NOT EXISTS voice_business.telephony_recording_events (
    tenant_id text NOT NULL,
    call_id uuid NOT NULL,
    event_id uuid NOT NULL,
    principal_id text NOT NULL,
    event text NOT NULL CHECK (event IN ('consented','stored','accessed','revoked','expired')),
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (tenant_id,event_id),
    FOREIGN KEY (tenant_id,call_id) REFERENCES voice_business.telephony_recordings(tenant_id,call_id),
    FOREIGN KEY (tenant_id,principal_id) REFERENCES voice_business.principals(tenant_id,principal_id)
);
