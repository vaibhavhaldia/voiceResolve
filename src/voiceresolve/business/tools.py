"""Bound, validated business operations shared by MCP and the local graph."""

from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
import json
from pathlib import Path
from typing import Annotated

import psycopg
from pydantic import BaseModel, ConfigDict, StringConstraints, ValidationError
from pydantic_core import to_jsonable_python

from .database import Database
from .policies.embedding import EmbeddingError, OllamaEmbedder
from .policies.retrieval import retrieve
from .provision import valid_tenant, valid_id
from .requests import TicketRequest, PolicyRequest
from .service import BusinessError, BusinessService, TOKEN
from .provider_access import ProviderGate, MeteredEmbedder


@dataclass(frozen=True)
class Credential:
    tenant_id: str
    principal_id: str
    token: str = field(repr=False)

    @classmethod
    def load(cls, path: Path, tenant_id: str, principal_id: str):
        if not valid_tenant(tenant_id) or not valid_id(principal_id):
            raise ValueError("Invalid tenant or principal identifier")
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            matches = [item for item in data["credentials"]
                       if item["tenant_id"] == tenant_id and item["principal_id"] == principal_id]
            if len(matches) != 1 or not TOKEN.fullmatch(matches[0]["token"]):
                raise ValueError
            return cls(tenant_id, principal_id, matches[0]["token"])
        except (OSError, ValueError, KeyError, TypeError):
            raise ValueError("Credential file does not contain a valid unique tenant/principal token") from None


class EmptyArgs(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class RecordArgs(EmptyArgs):
    record_id: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")]


class TicketArgs(TicketRequest):
    idempotency_key: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9._:-]{1,100}$")]


@dataclass(frozen=True)
class ToolSpec:
    description: str
    model: type[BaseModel]
    resource: str | None = None
    mutation: bool = False


TOOLS = {
    "identity.verify": ToolSpec("Verify the bound active identity and tenant feature status.", EmptyArgs),
    "customers.get": ToolSpec("Read an authorized customer record by customer ID.", RecordArgs, "customers"),
    "orders.get": ToolSpec("Read an authorized order status by order ID.", RecordArgs, "orders"),
    "payments.get": ToolSpec("Read an authorized payment status by payment ID.", RecordArgs, "payments"),
    "refunds.get": ToolSpec("Read an authorized refund status by refund ID.", RecordArgs, "refunds"),
    "support.get_ticket": ToolSpec("Read an authorized support ticket by ticket ID.", RecordArgs, "tickets"),
    "policies.search": ToolSpec("Search current, authorized policy evidence with citations and escalation status.",
                                PolicyRequest),
    "support.create_ticket": ToolSpec(
        "Create an authorized support ticket with a stable idempotency key. Requires explicit trusted write enablement.",
        TicketArgs, mutation=True),
}


def failure(code: str, status: int) -> dict:
    return {"ok": False, "error": {"code": code, "status": status}}


class BusinessTools:
    """No caller-selected identity; each operation re-authenticates the bound bearer."""

    def __init__(self, service: BusinessService, tenant_id: str, token: str, *,
                 expected_principal: str | None = None, embedder=None, allow_ticket_create: bool = False):
        self.service = service
        self.tenant_id = tenant_id
        self._token = token
        self.expected_principal = expected_principal
        self.embedder = embedder
        self.retrieval_mode = 'hybrid'
        self.allow_ticket_create = allow_ticket_create
        self.provider_gate = ProviderGate(self.authenticated)

    @classmethod
    def from_credential(cls, credential: Credential, *, allow_ticket_create: bool = False):
        return cls(BusinessService(Database.from_env()), credential.tenant_id, credential.token,
                   expected_principal=credential.principal_id, allow_ticket_create=allow_ticket_create)

    @contextmanager
    def authenticated(self):
        with self.service.authenticated(self.tenant_id, self._token) as repo:
            if self.expected_principal is not None and repo.actor.principal_id != self.expected_principal:
                raise BusinessError(401, "unauthorized")
            yield repo

    def execute_approved_ticket(self, arguments: dict) -> dict:
        """Internal dispatch after the workflow has verified a durable approval."""
        return self._call("support.create_ticket", arguments, approved=True)

    def reconcile_ticket(self, arguments: dict) -> dict:
        try:
            request = TicketArgs.model_validate(arguments)
            with self.authenticated() as repo:
                row = repo.reconcile_ticket(request.customer_id, request.subject, request.description,
                                            request.idempotency_key)
            return {"ok": True, "data": to_jsonable_python(row)}
        except BusinessError as error:
            return failure(error.code, error.status)
        except (psycopg.Error, ValueError):
            return failure("business_unavailable", 503)

    def call(self, name: str, arguments: dict | None) -> dict:
        return self._call(name, arguments)

    def _call(self, name: str, arguments: dict | None, *, approved: bool = False) -> dict:
        spec = TOOLS.get(name)
        if spec is None:
            return failure("unknown_tool", 404)
        try:
            if arguments is not None and not isinstance(arguments, dict):
                return failure("invalid_arguments", 422)
            request = spec.model.model_validate({} if arguments is None else arguments)
        except ValidationError:
            return failure("invalid_arguments", 422)
        try:
            with self.authenticated() as repo:
                if name == "identity.verify":
                    data = {"identity": asdict(repo.actor),
                            "features": {"business_enabled": repo.policy.business_enabled,
                                         "orders_enabled": repo.policy.orders_enabled,
                                         "refunds_enabled": repo.policy.refunds_enabled}}
                elif spec.resource is not None:
                    data = repo.get(spec.resource, request.record_id)
                elif name == "policies.search":
                    if not repo.policy.business_enabled:
                        raise BusinessError(403, "business_disabled")
                    adapter = self.embedder if self.embedder is not None else OllamaEmbedder.from_env()
                    data = retrieve(repo, MeteredEmbedder(self.provider_gate, adapter), mode=self.retrieval_mode, **request.model_dump())
                else:
                    if not (self.allow_ticket_create or approved):
                        raise BusinessError(403, "ticket_creation_disabled")
                    ticket, created = repo.create_ticket(request.customer_id, request.subject, request.description,
                                                         request.idempotency_key)
                    data = {"ticket": ticket, "created": created}
            # Commit the authenticated transaction before exposing a successful result.
            return {"ok": True, "data": to_jsonable_python(data)}
        except BusinessError as error:
            return failure(error.code, error.status)
        except EmbeddingError:
            return failure("policy_embedding_unavailable", 503)
        except (psycopg.Error, ValueError):
            return failure("business_unavailable", 503)
