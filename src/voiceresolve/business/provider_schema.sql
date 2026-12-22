CREATE TABLE IF NOT EXISTS voice_business.provider_access (
    tenant_id text NOT NULL REFERENCES voice_business.tenants(tenant_id),
    capability text NOT NULL,
    provider text NOT NULL,
    enabled boolean NOT NULL DEFAULT true,
    PRIMARY KEY (tenant_id, capability),
    CHECK ((capability, provider) IN (('embedding','ollama'), ('stt','whisper'), ('tts','platform')))
);

INSERT INTO voice_business.provider_access (tenant_id, capability, provider)
SELECT tenant_id, capability, provider
FROM voice_business.tenants
CROSS JOIN (VALUES ('embedding','ollama'), ('stt','whisper'), ('tts','platform')) AS p(capability,provider)
ON CONFLICT DO NOTHING;

CREATE TABLE IF NOT EXISTS voice_business.provider_usage_events (
    tenant_id text NOT NULL,
    principal_id text NOT NULL,
    call_id uuid NOT NULL,
    sequence smallint NOT NULL,
    request_id text NOT NULL CHECK (length(request_id) BETWEEN 1 AND 100),
    capability text NOT NULL,
    provider text NOT NULL,
    model text NOT NULL CHECK (length(model) BETWEEN 1 AND 200),
    operation text NOT NULL CHECK (operation IN ('identity','embed','transcribe','synthesize')),
    status text NOT NULL,
    metrics jsonb NOT NULL CHECK (jsonb_typeof(metrics)='object' AND octet_length(metrics::text) <= 4096),
    external_cost_usd numeric(12,6) NOT NULL DEFAULT 0 CHECK (external_cost_usd=0),
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (tenant_id, principal_id, call_id, sequence),
    FOREIGN KEY (tenant_id, principal_id) REFERENCES voice_business.principals(tenant_id, principal_id),
    FOREIGN KEY (tenant_id, capability) REFERENCES voice_business.provider_access(tenant_id, capability),
    CHECK ((capability, provider, operation) IN (('embedding','ollama','identity'),
        ('embedding','ollama','embed'), ('stt','whisper','transcribe'), ('tts','platform','synthesize'))),
    CHECK ((sequence=1 AND status='reserved') OR
           (sequence=2 AND status IN ('succeeded','failed','cancelled')))
);
CREATE INDEX IF NOT EXISTS provider_usage_recent ON voice_business.provider_usage_events
    (tenant_id, principal_id, created_at DESC);
