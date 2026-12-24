"""Tenant-only spending reports and encrypted request-only credential configuration."""

import base64
import binascii
from decimal import Decimal
import os

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from ..telephony.operations import policy_report
from .provider_access import usage_report
from .service import BusinessError


def _vault():
    encoded = os.environ.get("VOICE_BYOK_VAULT_KEY", "")
    try:
        key = base64.b64decode(encoded, altchars=b"-_", validate=True)
    except (ValueError, binascii.Error):
        key = b""
    return AESGCM(key) if len(key) == 32 else None


def _context(tenant, provider):
    return f"voiceresolve/byok/v1/{tenant}/{provider}".encode()


def _public(row):
    if not row:
        return None
    return {**row, "credential": "••••••••", "mode": "request_only", "approval_required": True}


def spending_report(repo):
    repo.settings()
    tenant = repo.actor.tenant_id
    summary = repo._conn.execute(
        """SELECT count(*) FILTER (WHERE decision='pending' AND expires_at>clock_timestamp()) AS pending,
                  count(*) FILTER (WHERE decision='approved') AS approved,
                  count(*) FILTER (WHERE decision='rejected') AS rejected
           FROM voice_business.billable_quotes WHERE tenant_id=%s""", (tenant,),
    ).fetchone()
    operations = policy_report(repo)
    actual = repo._conn.execute(
        """SELECT coalesce(sum(actual_external_usd), 0) AS total
           FROM voice_business.operation_reservations WHERE tenant_id=%s""", (tenant,),
    ).fetchone()["total"]
    byok = repo._conn.execute(
        """SELECT provider,monthly_cap_usd,session_cap_usd,updated_by,updated_at
           FROM voice_business.byok_settings WHERE tenant_id=%s""", (tenant,),
    ).fetchone()
    return {"tenant_id": tenant, "external_spend_usd": actual,
            "enforced_external_budget_usd": 0, "paid_dispatch_enabled": False,
            "local_usage": usage_report(repo, limit=1)["summary"],
            "calls_today": operations["calls_today"], "messages_today": operations["messages_today"],
            "quotes": summary, "byok": _public(byok), "vault_ready": _vault() is not None}


def save_byok(repo, request):
    repo.settings()
    vault = _vault()
    if vault is None:
        raise BusinessError(503, "byok_vault_unavailable")
    monthly = Decimal(request.monthly_cap_usd)
    session = Decimal(request.session_cap_usd)
    if not 0 < session <= monthly:
        raise BusinessError(422, "invalid_byok_caps")
    tenant, provider = repo.actor.tenant_id, request.provider
    nonce = os.urandom(12)
    ciphertext = nonce + vault.encrypt(nonce, request.credential.encode(), _context(tenant, provider))
    row = repo._conn.execute(
        """INSERT INTO voice_business.byok_settings
           (tenant_id,provider,credential_ciphertext,monthly_cap_usd,session_cap_usd,updated_by)
           VALUES (%s,%s,%s,%s,%s,%s)
           ON CONFLICT (tenant_id) DO UPDATE SET provider=EXCLUDED.provider,
               credential_ciphertext=EXCLUDED.credential_ciphertext,monthly_cap_usd=EXCLUDED.monthly_cap_usd,
               session_cap_usd=EXCLUDED.session_cap_usd,updated_by=EXCLUDED.updated_by,updated_at=clock_timestamp()
           RETURNING provider,monthly_cap_usd,session_cap_usd,updated_by,updated_at""",
        (tenant, provider, ciphertext, monthly, session, repo.actor.principal_id),
    ).fetchone()
    return _public(row)


def validate_byok(repo):
    """Check that the configured local vault can open the saved credential."""
    repo.settings()
    tenant = repo.actor.tenant_id
    row = repo._conn.execute(
        "SELECT provider,credential_ciphertext FROM voice_business.byok_settings WHERE tenant_id=%s", (tenant,),
    ).fetchone()
    if row is None:
        raise BusinessError(404, "byok_not_configured")
    vault = _vault()
    if vault is None:
        raise BusinessError(503, "byok_vault_unavailable")
    ciphertext = row["credential_ciphertext"]
    try:
        vault.decrypt(ciphertext[:12], ciphertext[12:], _context(tenant, row["provider"]))
    except InvalidTag:
        raise BusinessError(409, "byok_credential_unreadable") from None
    return {"status": "vault_verified", "provider_contacted": False}


def disable_byok(repo):
    repo.settings()
    repo._conn.execute("DELETE FROM voice_business.byok_settings WHERE tenant_id=%s", (repo.actor.tenant_id,))
    return {"byok": None}
