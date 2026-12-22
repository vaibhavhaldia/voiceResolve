CREATE TABLE IF NOT EXISTS voice_business.tenants (
    tenant_id text PRIMARY KEY CHECK (tenant_id ~ '^[a-z0-9][a-z0-9-]{0,62}$'),
    display_name text NOT NULL,
    kind text NOT NULL CHECK (kind IN ('commerce', 'fintech')),
    business_enabled boolean NOT NULL DEFAULT true,
    orders_enabled boolean NOT NULL,
    refunds_enabled boolean NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS voice_business.customers (
    tenant_id text NOT NULL REFERENCES voice_business.tenants(tenant_id),
    customer_id text NOT NULL,
    display_name text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, customer_id)
);

CREATE TABLE IF NOT EXISTS voice_business.principals (
    tenant_id text NOT NULL REFERENCES voice_business.tenants(tenant_id),
    principal_id text NOT NULL,
    role text NOT NULL CHECK (role IN ('tenant_admin', 'support_agent', 'customer')),
    customer_id text,
    token_digest text NOT NULL CHECK (length(token_digest) = 64),
    active boolean NOT NULL DEFAULT true,
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, principal_id),
    UNIQUE (token_digest),
    FOREIGN KEY (tenant_id, customer_id) REFERENCES voice_business.customers(tenant_id, customer_id),
    CHECK ((role = 'customer') = (customer_id IS NOT NULL))
);

CREATE TABLE IF NOT EXISTS voice_business.orders (
    tenant_id text NOT NULL,
    order_id text NOT NULL,
    customer_id text NOT NULL,
    status text NOT NULL CHECK (status IN ('placed','shipped','delivered','cancelled')),
    amount_minor bigint NOT NULL CHECK (amount_minor >= 0),
    currency text NOT NULL CHECK (currency ~ '^[A-Z]{3}$'),
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, order_id),
    UNIQUE (tenant_id, order_id, customer_id),
    FOREIGN KEY (tenant_id, customer_id) REFERENCES voice_business.customers(tenant_id, customer_id)
);

CREATE TABLE IF NOT EXISTS voice_business.payments (
    tenant_id text NOT NULL,
    payment_id text NOT NULL,
    customer_id text NOT NULL,
    order_id text,
    status text NOT NULL CHECK (status IN ('pending','captured','failed')),
    amount_minor bigint NOT NULL CHECK (amount_minor >= 0),
    currency text NOT NULL CHECK (currency ~ '^[A-Z]{3}$'),
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, payment_id),
    UNIQUE (tenant_id, payment_id, customer_id),
    FOREIGN KEY (tenant_id, customer_id) REFERENCES voice_business.customers(tenant_id, customer_id),
    FOREIGN KEY (tenant_id, order_id, customer_id)
        REFERENCES voice_business.orders(tenant_id, order_id, customer_id)
);

CREATE TABLE IF NOT EXISTS voice_business.refunds (
    tenant_id text NOT NULL,
    refund_id text NOT NULL,
    customer_id text NOT NULL,
    payment_id text NOT NULL,
    status text NOT NULL CHECK (status IN ('requested','pending','processed','rejected')),
    amount_minor bigint NOT NULL CHECK (amount_minor >= 0),
    currency text NOT NULL CHECK (currency ~ '^[A-Z]{3}$'),
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, refund_id),
    FOREIGN KEY (tenant_id, payment_id, customer_id)
        REFERENCES voice_business.payments(tenant_id, payment_id, customer_id)
);

CREATE TABLE IF NOT EXISTS voice_business.tickets (
    tenant_id text NOT NULL,
    ticket_id text NOT NULL,
    customer_id text NOT NULL,
    created_by text NOT NULL,
    idempotency_key text NOT NULL,
    subject text NOT NULL CHECK (length(subject) BETWEEN 1 AND 120),
    description text NOT NULL CHECK (length(description) BETWEEN 1 AND 2000),
    status text NOT NULL DEFAULT 'open' CHECK (status IN ('open','in_progress','closed')),
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, ticket_id),
    UNIQUE (tenant_id, created_by, idempotency_key),
    FOREIGN KEY (tenant_id, customer_id) REFERENCES voice_business.customers(tenant_id, customer_id),
    FOREIGN KEY (tenant_id, created_by) REFERENCES voice_business.principals(tenant_id, principal_id)
);

CREATE INDEX IF NOT EXISTS orders_customer_idx ON voice_business.orders(tenant_id, customer_id, order_id);
CREATE INDEX IF NOT EXISTS payments_customer_idx ON voice_business.payments(tenant_id, customer_id, payment_id);
CREATE INDEX IF NOT EXISTS refunds_customer_idx ON voice_business.refunds(tenant_id, customer_id, refund_id);
CREATE INDEX IF NOT EXISTS tickets_customer_idx ON voice_business.tickets(tenant_id, customer_id, ticket_id);
