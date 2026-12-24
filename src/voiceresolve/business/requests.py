"""Shared request validation for HTTP and MCP business operations."""

from datetime import date
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints


class TicketRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    customer_id: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")]
    subject: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
    description: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)]


class PolicyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    query: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]
    locale: Literal["en", "hi", "hinglish"] | None = None
    category: Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9-]{0,62}$")] | None = None
    as_of: date | None = None
    limit: Annotated[int, Field(strict=True, ge=1, le=8)] = 3
    max_hops: Literal[1, 2] = 2



class TenantSettingsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    business_enabled: bool
    orders_enabled: bool
    refunds_enabled: bool


class OperationPolicyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    enabled: bool | None = None
    call_limit: int | None = Field(default=None, ge=0, le=10000)
    message_limit: int | None = Field(default=None, ge=0, le=10000)


class WhatsAppConsentRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    customer_id: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
    recipient: str = Field(pattern=r"^demo-[a-z0-9-]{1,40}$")
    enabled: bool
    valid_minutes: int = Field(default=1440, ge=1, le=1440)


class WhatsAppQueueRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    ticket_id: str = Field(min_length=1, max_length=64)
    template: Literal["ticket_confirmation","ticket_followup"]
    request_id: str = Field(pattern=r"^[A-Za-z0-9._:-]{1,100}$")
    approved: bool


class BillableQuoteRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    channel: Literal["pstn","whatsapp"]
    destination: str = Field(min_length=1,max_length=64)
    max_seconds: int = Field(default=0,ge=0,le=180)
    estimate_usd: str = Field(min_length=1,max_length=32)


class BillableDecisionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    approved: bool


class InvestigationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    query: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]


class ByokRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    provider: Literal["openai", "anthropic", "twilio", "whatsapp"]
    credential: str = Field(min_length=8, max_length=512, pattern=r"^[!-~]+$", repr=False)
    monthly_cap_usd: str = Field(pattern=r"^[0-9]{1,6}(\.[0-9]{1,6})?$")
    session_cap_usd: str = Field(pattern=r"^[0-9]{1,6}(\.[0-9]{1,6})?$")
