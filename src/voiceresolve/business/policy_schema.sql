CREATE TABLE IF NOT EXISTS voice_business.policy_documents (
    tenant_id text NOT NULL REFERENCES voice_business.tenants(tenant_id),
    document_id text NOT NULL,
    version integer NOT NULL CHECK (version >= 1),
    title text NOT NULL,
    source text NOT NULL,
    locale text NOT NULL CHECK (locale IN ('en','hi','hinglish')),
    category text NOT NULL,
    audience text NOT NULL CHECK (audience IN ('customer','staff')),
    effective_from date NOT NULL,
    effective_until date,
    content_sha256 text NOT NULL CHECK (length(content_sha256) = 64),
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, document_id, version),
    CHECK (effective_until IS NULL OR effective_until > effective_from)
);

CREATE TABLE IF NOT EXISTS voice_business.policy_chunks (
    tenant_id text NOT NULL,
    document_id text NOT NULL,
    version integer NOT NULL,
    section_id text NOT NULL,
    chunk_index integer NOT NULL CHECK (chunk_index >= 1),
    heading text NOT NULL,
    content text NOT NULL CHECK (length(content) > 0),
    start_offset integer NOT NULL CHECK (start_offset >= 0),
    end_offset integer NOT NULL CHECK (end_offset > start_offset),
    references_json jsonb NOT NULL DEFAULT '[]'::jsonb CHECK (jsonb_typeof(references_json)='array'),
    PRIMARY KEY (tenant_id, document_id, version, section_id, chunk_index),
    FOREIGN KEY (tenant_id, document_id, version)
        REFERENCES voice_business.policy_documents(tenant_id, document_id, version),
    CHECK (end_offset - start_offset = length(content))
);

CREATE TABLE IF NOT EXISTS voice_business.policy_embeddings (
    tenant_id text NOT NULL,
    document_id text NOT NULL,
    version integer NOT NULL,
    section_id text NOT NULL,
    chunk_index integer NOT NULL,
    model text NOT NULL,
    model_digest text NOT NULL,
    embedding real[] NOT NULL CHECK (cardinality(embedding) BETWEEN 1 AND 4096),
    PRIMARY KEY (tenant_id, document_id, version, section_id, chunk_index, model, model_digest),
    FOREIGN KEY (tenant_id, document_id, version, section_id, chunk_index)
        REFERENCES voice_business.policy_chunks(tenant_id, document_id, version, section_id, chunk_index)
);

CREATE INDEX IF NOT EXISTS policy_scope_idx ON voice_business.policy_documents
    (tenant_id, locale, category, audience, document_id, version DESC, effective_from);
CREATE INDEX IF NOT EXISTS policy_model_idx ON voice_business.policy_embeddings
    (tenant_id, model, model_digest);
