"""Authenticated local SIP-provider webhook ingestion and transactional deduplication."""

from datetime import datetime, timezone
from hashlib import sha256
import hmac
import json
import os
from pathlib import Path
import re
import secrets
import stat
import time
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from ..business.database import set_scope
from ..business.provision import valid_tenant
from ..business.service import BusinessError
from .calls import load_call, transition

MAX_BODY = 8192
MAX_SKEW_SECONDS = 300
KEY_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON field")
        result[key] = value
    return result


class WebhookKeys:
    """Tenant-bound HMAC keys loaded from a private operator-managed file."""

    def __init__(self, keys):
        self._keys = {}
        for item in keys:
            if not isinstance(item, dict) or set(item) != {"tenant_id", "key_id", "secret"}:
                raise ValueError("Invalid webhook key record")
            tenant, key_id, secret = item["tenant_id"], item["key_id"], item["secret"]
            if (not isinstance(tenant, str) or not valid_tenant(tenant)
                    or not isinstance(key_id, str) or not KEY_ID.fullmatch(key_id)
                    or not isinstance(secret, str) or not re.fullmatch(r"[0-9a-f]{64}", secret)
                    or (tenant, key_id) in self._keys):
                raise ValueError("Invalid or duplicate webhook key record")
            self._keys[tenant, key_id] = bytes.fromhex(secret)
        if not self._keys:
            raise ValueError("Webhook key file is empty")

    @classmethod
    def load(cls, path: Path):
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
        with os.fdopen(fd, "r", encoding="utf-8") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077 or info.st_size > 65536:
                raise ValueError("Webhook key file must be a private regular file")
            try:
                data = json.load(stream, object_pairs_hook=_unique)
            except (ValueError, UnicodeError):
                raise ValueError("Invalid webhook key file") from None
        if (not isinstance(data, dict) or type(data.get("schema_version")) is not int
                or data["schema_version"] != 1 or not isinstance(data.get("keys"), list)):
            raise ValueError("Invalid webhook key file")
        return cls(data["keys"])

    def sign(self, tenant: str, key_id: str, timestamp: str, body: bytes) -> str:
        secret = self._keys.get((tenant, key_id))
        if secret is None:
            raise BusinessError(401, "webhook_unauthorized")
        prefix = f"voiceresolve.webhook.v1\n{tenant}\n{key_id}\n{timestamp}\n".encode("ascii")
        return "v1=" + hmac.new(secret, prefix + body, sha256).hexdigest()

    def verify(self, tenant, key_id, timestamp, signature, body, *, now=None):
        if (not isinstance(tenant, str) or not valid_tenant(tenant)
                or not isinstance(key_id, str) or not KEY_ID.fullmatch(key_id)
                or not isinstance(timestamp, str) or not re.fullmatch(r"[0-9]{1,12}", timestamp)
                or not isinstance(signature, str) or not re.fullmatch(r"v1=[0-9a-f]{64}", signature)):
            raise BusinessError(401, "webhook_unauthorized")
        if len(body) > MAX_BODY:
            raise BusinessError(413, "webhook_body_too_large")
        seconds = int(timestamp)
        if abs((time.time() if now is None else now) - seconds) > MAX_SKEW_SECONDS:
            raise BusinessError(401, "webhook_stale")
        expected = self.sign(tenant, key_id, timestamp, body)
        if not hmac.compare_digest(expected, signature):
            raise BusinessError(401, "webhook_unauthorized")
        return datetime.fromtimestamp(seconds, timezone.utc)


def generate_keys(path: Path, tenants, key_id="local-v1"):
    if not KEY_ID.fullmatch(key_id) or not tenants or len(set(tenants)) != len(tenants):
        raise ValueError("Invalid webhook tenant/key selection")
    if not all(valid_tenant(tenant) for tenant in tenants):
        raise ValueError("Invalid webhook tenant")
    records = [{"tenant_id": tenant, "key_id": key_id, "secret": secrets.token_hex(32)} for tenant in tenants]
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump({"schema_version": 1, "keys": records}, stream)
            stream.write("\n")
    except BaseException:
        path.unlink(missing_ok=True)
        raise
    return {"key_file": str(path), "key_id": key_id, "tenants": list(tenants)}


class WebhookEvent(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    schema_version: Literal[1]
    event_id: str = Field(pattern=r"^[A-Za-z0-9._:-]{1,100}$")
    call_id: str = Field(pattern=r"^[0-9a-fA-F-]{32,36}$")
    status: Literal["ringing", "answered", "completed", "rejected", "failed", "timed_out", "cancelled"]


class MissedCallEvent(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    schema_version: Literal[1]
    event_type: Literal["missed_call"]
    event_id: str = Field(pattern=r"^[A-Za-z0-9._:-]{1,100}$")
    inbound_call_id: str = Field(pattern=r"^[0-9a-fA-F-]{32,36}$")
    destination: str = Field(pattern=r"^[0-9]{1,15}$")
    reason: Literal["no_answer","busy","abandoned"]
    verified_destination: bool
    occurred_at: int = Field(ge=0, le=4102444800)


def ingest(database, keys, tenant, key_id, timestamp, signature, body, *, callback_routes=None):
    signed_at = keys.verify(tenant, key_id, timestamp, signature, body)
    try:
        data = json.loads(body, object_pairs_hook=_unique)
        missed = isinstance(data,dict) and data.get("event_type")=="missed_call"
        event = (MissedCallEvent if missed else WebhookEvent).model_validate(data)
        call_id = UUID(event.inbound_call_id if missed else event.call_id)
    except (ValidationError, ValueError, UnicodeError):
        raise BusinessError(422, "invalid_webhook_event") from None
    fingerprint = sha256(body).hexdigest()

    # Only verified tenant-bound provider traffic may enter this internal RLS scope.
    with database.transaction() as conn:
        set_scope(conn, tenant, "telephony_webhook")
        conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
                     (f"telephony-hook:{tenant}:{event.event_id}",))
        existing = conn.execute(
            """SELECT body_sha256,call_id,disposition FROM voice_business.telephony_webhook_events
               WHERE tenant_id=%s AND event_id=%s""", (tenant, event.event_id),
        ).fetchone()
        if missed:
            if existing:
                raise BusinessError(409,"webhook_event_conflict")
            from ..jobs.callbacks import ingest_missed
            return ingest_missed(conn,tenant,event,key_id,fingerprint,signed_at,callback_routes)
        if conn.execute("SELECT 1 FROM voice_business.missed_webhook_receipts WHERE tenant_id=%s AND event_id=%s",
                        (tenant,event.event_id)).fetchone():
            raise BusinessError(409,"webhook_event_conflict")
        if existing:
            if existing["body_sha256"] != fingerprint:
                raise BusinessError(409, "webhook_event_conflict")
            call = load_call(conn, tenant, existing["call_id"])
            return {"event_id": event.event_id, "call_id": call["call_id"], "duplicate": True,
                    "applied": False, "status": call["status"], "disposition": existing["disposition"]}

        call, applied = transition(conn, tenant, call_id, event.status, "webhook", "provider_" + event.status)
        disposition = "applied" if applied else "ignored"
        conn.execute(
            """INSERT INTO voice_business.telephony_webhook_events
               (tenant_id,event_id,call_id,key_id,body_sha256,provider_status,disposition,signed_at)
               VALUES (%s,%s,%s,%s,%s,%s,%s,%s)""",
            (tenant, event.event_id, call_id, key_id, fingerprint, event.status, disposition, signed_at),
        )
        return {"event_id": event.event_id, "call_id": call_id, "duplicate": False,
                "applied": applied, "status": call["status"], "disposition": disposition}
