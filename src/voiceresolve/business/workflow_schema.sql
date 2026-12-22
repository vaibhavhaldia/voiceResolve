CREATE TABLE IF NOT EXISTS voice_business.workflow_checkpoints (
    tenant_id text NOT NULL,
    principal_id text NOT NULL,
    request_id text NOT NULL CHECK (request_id ~ '^[A-Za-z0-9._:-]{1,80}$'),
    sequence integer NOT NULL CHECK (sequence > 0),
    state jsonb NOT NULL CHECK (jsonb_typeof(state) = 'object'),
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (tenant_id, principal_id, request_id, sequence),
    FOREIGN KEY (tenant_id, principal_id) REFERENCES voice_business.principals(tenant_id, principal_id)
);
