CREATE TABLE IF NOT EXISTS voice_business.byok_settings (
    tenant_id text PRIMARY KEY REFERENCES voice_business.tenants(tenant_id),
    provider text NOT NULL CHECK (provider IN ('openai', 'anthropic', 'twilio', 'whatsapp')),
    credential_ciphertext bytea NOT NULL,
    monthly_cap_usd numeric(12,6) NOT NULL CHECK (monthly_cap_usd > 0),
    session_cap_usd numeric(12,6) NOT NULL CHECK (session_cap_usd > 0 AND session_cap_usd <= monthly_cap_usd),
    updated_by text NOT NULL,
    updated_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    FOREIGN KEY (tenant_id,updated_by) REFERENCES voice_business.principals(tenant_id,principal_id)
);
