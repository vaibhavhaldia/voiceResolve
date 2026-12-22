import hashlib
import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import shutil
import subprocess
import tempfile

import pytest

psycopg = pytest.importorskip("psycopg")
pytest.importorskip("fastapi")
from fastapi.testclient import TestClient

from voiceresolve.business.api import create_app
from voiceresolve.business.database import Database, local_dsn, migrate, set_scope
from voiceresolve.business.provision import provision_demo, provision_principal, provision_tenant, rotate_token


def postgres_tools():
    initdb = shutil.which("initdb")
    pg_ctl = shutil.which("pg_ctl")
    if not initdb or not pg_ctl:
        pg_config = shutil.which("pg_config")
        if pg_config:
            bindir = subprocess.check_output([pg_config, "--bindir"], text=True).strip()
            initdb, pg_ctl = str(Path(bindir) / "initdb"), str(Path(bindir) / "pg_ctl")
    if not initdb or not pg_ctl or not Path(initdb).is_file() or not Path(pg_ctl).is_file():
        candidates = sorted(Path("/usr/lib/postgresql").glob("*/bin/initdb"))
        if not candidates:
            pytest.skip("Local PostgreSQL server tools are unavailable")
        initdb = str(candidates[-1])
        pg_ctl = str(candidates[-1].with_name("pg_ctl"))
    return initdb, pg_ctl


@pytest.fixture(scope="module")
def pg():
    if os.getuid() == 0:
        pytest.skip("PostgreSQL initdb requires a non-root user")
    initdb, pg_ctl = postgres_tools()
    # Use a short private directory so Unix sockets fit on macOS and Linux.
    with tempfile.TemporaryDirectory(prefix="vrpg-", dir="/tmp") as directory:
        base = Path(directory)
        data = base / "data"
        socket = base / "socket"
        socket.mkdir(mode=0o700)
        subprocess.run([initdb, "-D", str(data), "--username=vr_admin", "--auth-local=trust",
                        "--auth-host=reject", "--no-locale", "--encoding=UTF8"],
                       check=True, capture_output=True, text=True)
        subprocess.run([pg_ctl, "-D", str(data), "-l", str(base / "server.log"),
                        "-o", f"-h '' -k {socket} -p 55433", "-w", "start"],
                       check=True, capture_output=True, text=True)
        try:
            admin = f"host={socket} port=55433 dbname=postgres user=vr_admin"
            runtime = f"host={socket} port=55433 dbname=postgres user=vr_business_app"
            migrate(admin)
            credentials = provision_demo(admin)
            yield admin, runtime, {(item["tenant_id"], item["principal_id"]): item["token"] for item in credentials}
        finally:
            subprocess.run([pg_ctl, "-D", str(data), "-w", "stop", "-m", "fast"],
                           check=True, capture_output=True, text=True)


@pytest.fixture
def client(pg):
    with TestClient(create_app(Database(pg[1]))) as client:
        yield client


def auth(pg, tenant="commerce", principal="customer-1"):
    return {"Authorization": f"Bearer {pg[2][tenant, principal]}"}


def url(tenant, resource):
    return f"/v1/tenants/{tenant}/{resource}"


def test_local_connection_policy():
    assert "127.0.0.1" in local_dsn("host=localhost dbname=demo user=app")
    for dsn in ("host=example.com dbname=demo user=app",
                "host=localhost hostaddr=8.8.8.8 dbname=demo user=app",
                "dbname=demo user=app", "host=/tmp dbname=demo user=app service=other"):
        with pytest.raises(ValueError):
            local_dsn(dsn)


def test_provisioning_idempotent_and_runtime_role(pg):
    admin, runtime, tokens = pg
    assert len(tokens) == 8
    migrate(admin)
    assert provision_demo(admin) == []
    Database(runtime).check()
    with pytest.raises(ValueError, match="restricted runtime role"):
        Database(admin).check()
    with psycopg.connect(admin) as conn:
        stored = conn.execute("SELECT token_digest FROM voice_business.principals WHERE tenant_id='commerce' "
                              "AND principal_id='customer-1'").fetchone()[0]
        assert stored == hashlib.sha256(tokens["commerce", "customer-1"].encode()).hexdigest()
        assert stored != tokens["commerce", "customer-1"]


def test_database_rls_denies_missing_scope_and_cross_customer(pg):
    with psycopg.connect(pg[1]) as conn:
        assert conn.execute("SELECT count(*) FROM voice_business.payments").fetchone()[0] == 0
        set_scope(conn, "commerce", "customer", "CUST-001", "customer-1")
        assert conn.execute("SELECT tenant_id,customer_id,payment_id FROM voice_business.payments").fetchall() == [
            ("commerce", "CUST-001", "VR-PAY-7301")
        ]
        assert conn.execute("SELECT count(*) FROM voice_business.payments WHERE tenant_id='fintech'").fetchone()[0] == 0
        conn.commit()
        assert conn.execute("SELECT count(*) FROM voice_business.payments").fetchone()[0] == 0


def test_database_write_permissions_and_composite_foreign_key(pg):
    with psycopg.connect(pg[1]) as conn:
        set_scope(conn, "commerce", "tenant_admin", "", "admin")
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute("UPDATE voice_business.payments SET status='captured'")
        conn.rollback()
        set_scope(conn, "commerce", "customer", "CUST-001", "customer-1")
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute("""INSERT INTO voice_business.tickets
              (tenant_id,ticket_id,customer_id,created_by,idempotency_key,subject,description)
              VALUES ('commerce','bad-ticket','CUST-001','agent','bad','subject','description')""")
        conn.rollback()
    with psycopg.connect(pg[0]) as conn:
        with pytest.raises(psycopg.errors.ForeignKeyViolation):
            conn.execute("""INSERT INTO voice_business.refunds
              (tenant_id,refund_id,customer_id,payment_id,status,amount_minor,currency)
              VALUES ('commerce','BAD','CUST-002','VR-PAY-7301','pending',100,'INR')""")
        conn.rollback()


def test_authentication_tenant_and_owner_isolation(client, pg):
    assert client.get(url("commerce", "orders/VR-4812")).status_code == 401
    assert client.get(url("commerce", "orders/VR-4812"), headers={"Authorization": "Bearer invalid"}).status_code == 401
    assert client.get(url("fintech", "payments/VR-PAY-7301"), headers=auth(pg)).status_code == 401
    for resource in ("customers/CUST-002", "orders/VR-4813", "payments/VR-PAY-7302",
                     "refunds/VR-REF-9002", "customers/CUST-002/orders"):
        response = client.get(url("commerce", resource), headers=auth(pg))
        assert response.status_code == 404 and response.json() == {"error": "not_found"}
    assert client.get(url("commerce", "customers"), headers=auth(pg)).json()["items"][0]["customer_id"] == "CUST-001"
    assert len(client.get(url("commerce", "customers"), headers=auth(pg)).json()["items"]) == 1
    assert len(client.get(url("commerce", "customers"), headers=auth(pg, principal="agent")).json()["items"]) == 2


def test_customer_order_payment_refund_and_feature_settings(client, pg):
    commerce = auth(pg)
    fintech = auth(pg, tenant="fintech")
    assert client.get(url("commerce", "orders/VR-4812"), headers=commerce).json()["status"] == "shipped"
    assert client.get(url("commerce", "refunds/VR-REF-9001"), headers=commerce).json()["status"] == "pending"
    payment = client.get(url("commerce", "payments/VR-PAY-7301"), headers=commerce).json()
    other = client.get(url("fintech", "payments/VR-PAY-7301"), headers=fintech).json()
    assert (payment["status"], payment["amount_minor"]) == ("captured", 129900)
    assert (other["status"], other["amount_minor"]) == ("failed", 249900)
    assert client.get(url("fintech", "orders/VR-4812"), headers=fintech).json() == {"error": "feature_disabled"}
    assert client.get(url("fintech", "refunds/VR-REF-9001"), headers=fintech).status_code == 403
    for principal in ("customer-1", "agent"):
        assert client.get(url("commerce", "settings"), headers=auth(pg, principal=principal)).status_code == 403
    settings = client.get(url("commerce", "settings"), headers=auth(pg, principal="admin")).json()
    assert settings["orders_enabled"] and settings["refunds_enabled"]
    assert client.get(url("fintech", "settings"), headers=auth(pg, "fintech", "admin")).json()["kind"] == "fintech"
    assert client.get(url("commerce", "customers/CUST-001"), headers=commerce).json()["customer_id"] == "CUST-001"
    assert client.post(url("commerce", "refunds/VR-REF-9001"), headers=commerce).status_code == 405


def test_ticket_idempotency_and_customer_scope(client, pg):
    headers = {**auth(pg), "Idempotency-Key": "test-ticket-1"}
    body = {"customer_id": "CUST-001", "subject": "Delivery question", "description": "Please investigate."}
    endpoint = url("commerce", "support/tickets")
    first = client.post(endpoint, headers=headers, json=body)
    repeated = client.post(endpoint, headers=headers, json=body)
    assert (first.status_code, repeated.status_code) == (201, 200)
    assert first.json() == repeated.json()
    ticket_id = first.json()["ticket_id"]
    assert client.post(endpoint, headers=headers, json={**body, "subject": "Different"}).status_code == 409
    assert client.post(endpoint, headers=headers, json={**body, "customer_id": "CUST-002"}).status_code == 404
    assert client.get(endpoint + "/" + ticket_id, headers=auth(pg, principal="customer-2")).status_code == 404
    assert client.get(endpoint + "/" + ticket_id, headers=auth(pg, principal="agent")).status_code == 200
    assert client.get(url("fintech", "support/tickets/" + ticket_id), headers=auth(pg, "fintech")).status_code == 404
    assert len(client.get(endpoint, headers=auth(pg)).json()["items"]) == 1
    assert client.post(endpoint, headers=auth(pg), json=body).status_code == 422
    assert client.post(endpoint, headers={**auth(pg), "Idempotency-Key": "other"},
                       json={**body, "tenant_id": "fintech"}).json() == {"error": "invalid_request"}


def test_ticket_concurrent_retries(client, pg):
    headers = {**auth(pg), "Idempotency-Key": "concurrent-1"}
    body = {"customer_id": "CUST-001", "subject": "Payment question", "description": "Investigate payment."}
    endpoint = url("commerce", "support/tickets")
    def submit(_):
        response = client.post(endpoint, headers=headers, json=body)
        return response.status_code, response.json()
    with ThreadPoolExecutor(max_workers=4) as executor:
        results = list(executor.map(submit, range(4)))
    assert sorted(status for status, _ in results) == [200, 200, 200, 201]
    assert len({row["ticket_id"] for _, row in results}) == 1


def test_provision_tenant_and_rotate_token(client, pg):
    admin, _, tokens = pg
    new = provision_tenant(admin, "test-tenant", "Test Tenant", "fintech")
    assert provision_tenant(admin, "test-tenant", "Test Tenant", "fintech") == []
    assert len(new) == 1
    new_headers = {"Authorization": f"Bearer {new[0]['token']}"}
    assert client.get(url("test-tenant", "me"), headers=new_headers).json()["role"] == "tenant_admin"
    assert client.get(url("commerce", "me"), headers=new_headers).status_code == 401
    new_token = rotate_token(admin, "test-tenant", "admin")
    assert client.get(url("test-tenant", "me"), headers=new_headers).status_code == 401
    assert client.get(url("test-tenant", "me"), headers={"Authorization": f"Bearer {new_token['token']}"}).status_code == 200
    with pytest.raises(ValueError, match="incompatible kind"):
        provision_tenant(admin, "test-tenant", "Test Tenant", "commerce")



def test_provision_role_binding_and_tenant_feature_gate(client, pg):
    admin, _, _ = pg
    created = provision_principal(admin, "commerce", "extra-agent", "support_agent")
    assert len(created) == 1
    assert provision_principal(admin, "commerce", "extra-agent", "support_agent") == []
    with pytest.raises(ValueError, match="binding"):
        provision_principal(admin, "commerce", "bad-customer", "customer")
    with pytest.raises(ValueError, match="incompatible"):
        provision_principal(admin, "commerce", "extra-agent", "tenant_admin")
    with pytest.raises(ValueError, match="Customer not found"):
        provision_principal(admin, "commerce", "bad-customer", "customer", "UNKNOWN")
    agent_headers = {"Authorization": f"Bearer {created[0]['token']}"}
    assert client.get(url("commerce", "customers/CUST-002"), headers=agent_headers).status_code == 200
    assert client.get(url("commerce", "settings"), headers=agent_headers).status_code == 403
    with psycopg.connect(admin) as conn:
        conn.execute("UPDATE voice_business.tenants SET business_enabled=false WHERE tenant_id='commerce'")
    try:
        result = client.get(url("commerce", "orders/VR-4812"), headers=auth(pg))
        assert result.status_code == 403 and result.json() == {"error": "business_disabled"}
        assert client.get(url("commerce", "settings"), headers=auth(pg, principal="admin")).json()["business_enabled"] is False
    finally:
        with psycopg.connect(admin) as conn:
            conn.execute("UPDATE voice_business.tenants SET business_enabled=true WHERE tenant_id='commerce'")
