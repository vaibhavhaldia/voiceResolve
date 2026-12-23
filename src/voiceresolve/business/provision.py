"""Trusted local provisioning of synthetic tenants and opaque credentials."""

import hashlib
import re
import secrets

from .database import connect, set_scope

TENANT_PATTERN = re.compile(r"[a-z0-9][a-z0-9-]{0,62}")
ID_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}")


def valid_tenant(value: str) -> bool:
    return bool(TENANT_PATTERN.fullmatch(value))


def valid_id(value: str) -> bool:
    return bool(ID_PATTERN.fullmatch(value))


def digest_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _credential(conn, tenant_id: str, principal_id: str, role: str, customer_id: str | None):
    token = secrets.token_urlsafe(32)
    row = conn.execute(
        """INSERT INTO voice_business.principals
           (tenant_id, principal_id, role, customer_id, token_digest)
           VALUES (%s,%s,%s,%s,%s) ON CONFLICT (tenant_id,principal_id) DO NOTHING
           RETURNING principal_id""",
        (tenant_id, principal_id, role, customer_id, digest_token(token)),
    ).fetchone()
    if row:
        return {"tenant_id": tenant_id, "principal_id": principal_id, "role": role,
                "customer_id": customer_id, "token": token}
    existing = conn.execute(
        "SELECT role, customer_id FROM voice_business.principals WHERE tenant_id=%s AND principal_id=%s",
        (tenant_id, principal_id),
    ).fetchone()
    if existing != {"role": role, "customer_id": customer_id}:
        raise ValueError("Existing principal has incompatible role or customer binding")
    return None


def _tenant(conn, tenant_id: str, name: str, kind: str):
    if not valid_tenant(tenant_id) or kind not in ("commerce", "fintech") or not 1 <= len(name.strip()) <= 120:
        raise ValueError("Invalid tenant identifier, display name or kind")
    set_scope(conn, tenant_id, "tenant_admin")
    commerce = kind == "commerce"
    conn.execute(
        """INSERT INTO voice_business.tenants
           (tenant_id,display_name,kind,orders_enabled,refunds_enabled)
           VALUES (%s,%s,%s,%s,%s) ON CONFLICT (tenant_id) DO NOTHING""",
        (tenant_id, name.strip(), kind, commerce, commerce),
    )
    existing = conn.execute("SELECT kind FROM voice_business.tenants WHERE tenant_id=%s", (tenant_id,)).fetchone()
    if existing is None or existing["kind"] != kind:
        raise ValueError("Existing tenant has incompatible kind")
    conn.execute("INSERT INTO voice_business.operation_policies(tenant_id) VALUES (%s) ON CONFLICT DO NOTHING", (tenant_id,))
    conn.execute("""INSERT INTO voice_business.provider_access (tenant_id,capability,provider)
                    VALUES (%s,'embedding','ollama'),(%s,'stt','whisper'),(%s,'tts','platform')
                    ON CONFLICT DO NOTHING""", (tenant_id, tenant_id, tenant_id))


def provision_tenant(admin_dsn: str, tenant_id: str, name: str, kind: str) -> list[dict]:
    """Create a tenant and an initial administrator; reruns never rotate tokens."""
    with connect(admin_dsn) as conn:
        _tenant(conn, tenant_id, name, kind)
        credential = _credential(conn, tenant_id, "admin", "tenant_admin", None)
        return [credential] if credential else []


def provision_demo(admin_dsn: str) -> list[dict]:
    """Populate both fictional tenants transactionally, preserving any existing rows."""
    credentials = []
    with connect(admin_dsn) as conn:
        for tenant, kind, name in (("commerce", "commerce", "Demo Commerce"),
                                    ("fintech", "fintech", "Demo Fintech")):
            _tenant(conn, tenant, name, kind)
            for customer_id, label in (("CUST-001", "Customer One"), ("CUST-002", "Customer Two")):
                conn.execute("""INSERT INTO voice_business.customers (tenant_id,customer_id,display_name)
                                VALUES (%s,%s,%s) ON CONFLICT (tenant_id,customer_id) DO NOTHING""",
                             (tenant, customer_id, f"{name} {label}"))
            for principal_id, role, customer in (("admin", "tenant_admin", None),
                                                 ("agent", "support_agent", None),
                                                 ("customer-1", "customer", "CUST-001"),
                                                 ("customer-2", "customer", "CUST-002")):
                credential = _credential(conn, tenant, principal_id, role, customer)
                if credential:
                    credentials.append(credential)
            for index, customer in enumerate(("CUST-001", "CUST-002")):
                order = f"VR-{4812 + index}" if kind == "commerce" else None
                payment = f"VR-PAY-{7301 + index}"
                amount = (129900 if kind == "commerce" else 249900) + index * 10000
                if order:
                    conn.execute("""INSERT INTO voice_business.orders
                        (tenant_id,order_id,customer_id,status,amount_minor,currency)
                        VALUES (%s,%s,%s,%s,%s,'INR') ON CONFLICT (tenant_id,order_id) DO NOTHING""",
                        (tenant, order, customer, "shipped" if index == 0 else "delivered", amount))
                conn.execute("""INSERT INTO voice_business.payments
                    (tenant_id,payment_id,customer_id,order_id,status,amount_minor,currency)
                    VALUES (%s,%s,%s,%s,%s,%s,'INR') ON CONFLICT (tenant_id,payment_id) DO NOTHING""",
                    (tenant, payment, customer, order,
                     "captured" if kind == "commerce" else "failed", amount))
                if order:
                    conn.execute("""INSERT INTO voice_business.refunds
                        (tenant_id,refund_id,customer_id,payment_id,status,amount_minor,currency)
                        VALUES (%s,%s,%s,%s,%s,%s,'INR') ON CONFLICT (tenant_id,refund_id) DO NOTHING""",
                        (tenant, f"VR-REF-{9001 + index}", customer, payment,
                         "pending" if index == 0 else "processed", amount))
    return credentials


def rotate_token(admin_dsn: str, tenant_id: str, principal_id: str) -> dict:
    """Trusted local operator rotation. The previous bearer becomes invalid."""
    if not valid_tenant(tenant_id) or not valid_id(principal_id):
        raise ValueError("Invalid tenant or principal identifier")
    token = secrets.token_urlsafe(32)
    with connect(admin_dsn) as conn:
        set_scope(conn, tenant_id, "tenant_admin")
        row = conn.execute(
            """UPDATE voice_business.principals SET token_digest=%s
               WHERE tenant_id=%s AND principal_id=%s AND active
               RETURNING role,customer_id""",
            (digest_token(token), tenant_id, principal_id),
        ).fetchone()
        if row is None:
            raise ValueError("Active principal not found")
    return {"tenant_id": tenant_id, "principal_id": principal_id, **row, "token": token}


def provision_principal(admin_dsn: str, tenant_id: str, principal_id: str,
                        role: str, customer_id: str | None = None) -> list[dict]:
    """Trusted local operator creates a role-bound identity without rotating an existing token."""
    if (not valid_tenant(tenant_id) or not valid_id(principal_id)
            or role not in ("tenant_admin", "support_agent", "customer")
            or (role == "customer") != (customer_id is not None)
            or (customer_id is not None and not valid_id(customer_id))):
        raise ValueError("Invalid principal role or customer binding")
    with connect(admin_dsn) as conn:
        set_scope(conn, tenant_id, "tenant_admin")
        if conn.execute("SELECT 1 FROM voice_business.tenants WHERE tenant_id=%s", (tenant_id,)).fetchone() is None:
            raise ValueError("Tenant not found")
        if customer_id is not None and conn.execute(
            "SELECT 1 FROM voice_business.customers WHERE tenant_id=%s AND customer_id=%s",
            (tenant_id, customer_id),
        ).fetchone() is None:
            raise ValueError("Customer not found in tenant")
        credential = _credential(conn, tenant_id, principal_id, role, customer_id)
        return [credential] if credential else []
