CREATE TABLE IF NOT EXISTS voice_business.mobile_voice_history (
    tenant_id text NOT NULL,
    principal_id text NOT NULL,
    session_id text NOT NULL CHECK (session_id ~ '^[a-f0-9]{32}$'),
    started_at timestamptz NOT NULL,
    ended_at timestamptz NOT NULL CHECK (ended_at >= started_at),
    mode text NOT NULL CHECK (mode IN ('conversation','business')),
    state text NOT NULL CHECK (state IN ('ended','error')),
    reason text,
    sequence integer NOT NULL CHECK (sequence >= 0),
    turns jsonb NOT NULL CHECK (jsonb_typeof(turns)='array' AND jsonb_array_length(turns)<=100
                                AND octet_length(turns::text)<=4194304),
    summary jsonb NOT NULL CHECK (jsonb_typeof(summary)='object' AND octet_length(summary::text)<=65536),
    PRIMARY KEY (tenant_id,principal_id,session_id),
    FOREIGN KEY (tenant_id,principal_id) REFERENCES voice_business.principals(tenant_id,principal_id)
);
CREATE INDEX IF NOT EXISTS mobile_voice_history_recent
    ON voice_business.mobile_voice_history(tenant_id,principal_id,ended_at DESC,session_id DESC);
