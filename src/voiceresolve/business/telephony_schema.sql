CREATE TABLE IF NOT EXISTS voice_business.telephony_calls (
    tenant_id text NOT NULL,
    call_id uuid NOT NULL,
    principal_id text NOT NULL,
    request_id text NOT NULL CHECK (request_id ~ '^[A-Za-z0-9._:-]{1,100}$'),
    request_sha256 text NOT NULL CHECK (request_sha256 ~ '^[0-9a-f]{64}$'),
    destination text NOT NULL CHECK (destination ~ '^[0-9]{1,15}$'),
    codec text NOT NULL CHECK (codec IN ('PCMU', 'PCMA')),
    provider_mode text NOT NULL CHECK (provider_mode IN ('fake', 'local')),
    max_seconds integer NOT NULL CHECK (max_seconds > 0),
    status text NOT NULL CHECK (status IN ('dialing', 'ringing', 'answered', 'cancel_requested',
                                           'completed', 'rejected', 'failed', 'timed_out', 'cancelled')),
    sequence integer NOT NULL CHECK (sequence > 0),
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    updated_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    ended_at timestamptz,
    PRIMARY KEY (tenant_id, call_id),
    UNIQUE (tenant_id, principal_id, request_id),
    FOREIGN KEY (tenant_id, principal_id) REFERENCES voice_business.principals(tenant_id, principal_id),
    CHECK ((ended_at IS NOT NULL) = (status IN ('completed','rejected','failed','timed_out','cancelled')))
);

CREATE TABLE IF NOT EXISTS voice_business.telephony_call_events (
    tenant_id text NOT NULL,
    call_id uuid NOT NULL,
    sequence integer NOT NULL CHECK (sequence > 0),
    status text NOT NULL CHECK (status IN ('dialing', 'ringing', 'answered', 'cancel_requested',
                                          'completed', 'rejected', 'failed', 'timed_out', 'cancelled')),
    source text NOT NULL CHECK (source IN ('outbound', 'operator', 'webhook')),
    detail text NOT NULL CHECK (detail ~ '^[a-z0-9_:-]{1,80}$'),
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (tenant_id, call_id, sequence),
    FOREIGN KEY (tenant_id, call_id) REFERENCES voice_business.telephony_calls(tenant_id, call_id)
);

CREATE TABLE IF NOT EXISTS voice_business.telephony_webhook_events (
    tenant_id text NOT NULL,
    event_id text NOT NULL CHECK (event_id ~ '^[A-Za-z0-9._:-]{1,100}$'),
    call_id uuid NOT NULL,
    key_id text NOT NULL CHECK (key_id ~ '^[A-Za-z0-9_-]{1,64}$'),
    body_sha256 text NOT NULL CHECK (body_sha256 ~ '^[0-9a-f]{64}$'),
    provider_status text NOT NULL CHECK (provider_status IN ('ringing','answered','completed',
                                                           'rejected','failed','timed_out','cancelled')),
    disposition text NOT NULL CHECK (disposition IN ('applied','ignored')),
    signed_at timestamptz NOT NULL,
    received_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (tenant_id, event_id),
    FOREIGN KEY (tenant_id, call_id) REFERENCES voice_business.telephony_calls(tenant_id, call_id)
);
