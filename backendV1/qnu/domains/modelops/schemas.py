"""DTOs for ModelOps providers, credentials and system model defaults."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Any, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, field_validator

from qnu.domains.modelops.capacity.schemas import ModelTokenLimits, OperationalBudget
from qnu.domains.modelops.reasoning import ReasoningPolicy

ProviderType = Literal[
    "openai_compatible", "gemini", "local", "ollama", "llamacpp", "mineru", "mistral"
]
Capability = Literal["chat", "embedding", "rerank", "ocr"]


def _strip(value: object) -> object:
    return value.strip() if isinstance(value, str) else value


def _strip_optional(value: object) -> object:
    if isinstance(value, str):
        cleaned = value.strip()
        return cleaned or None
    return value


def _validate_http_url(value: str) -> str:
    if any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in value):
        raise ValueError("base_url không được chứa khoảng trắng hoặc ký tự điều khiển.")
    parsed = urlsplit(value)
    if parsed.scheme.lower() not in ("http", "https") or not parsed.hostname:
        raise ValueError("base_url phải là URL http:// hoặc https:// hợp lệ có tên miền/IP.")
    return value


class ProviderCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(..., min_length=2, max_length=255)
    provider_type: ProviderType
    base_url: str = Field(..., min_length=8, max_length=1024)
    model_name: str = Field(..., min_length=1, max_length=200)
    display_name: str | None = Field(None, max_length=120)
    capabilities: list[Capability] = Field(..., min_length=1)
    priority: int = Field(5, ge=1, le=10)
    timeout_seconds: int = Field(30, ge=1, le=600)
    token_limits: ModelTokenLimits | None = None
    embedding_dimension: int | None = Field(None, strict=True, gt=0, le=65536)

    @field_validator("name", "base_url", "model_name", mode="before")
    @classmethod
    def normalize_text(cls, value: object) -> object:
        return _strip(value)

    @field_validator("display_name", mode="before")
    @classmethod
    def normalize_display_name(cls, value: object) -> object:
        return _strip_optional(value)

    @field_validator("base_url")
    @classmethod
    def validate_base_url(cls, value: str) -> str:
        return _validate_http_url(value)

    @field_validator("capabilities")
    @classmethod
    def dedupe_capabilities(cls, value: list[str]) -> list[str]:
        unique = list(dict.fromkeys(value))
        if len(unique) != len(value):
            raise ValueError("Capabilities không được trùng.")
        return unique


class ProviderUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str | None = Field(None, min_length=2, max_length=255)
    base_url: str | None = Field(None, min_length=8, max_length=1024)
    model_name: str | None = Field(None, min_length=1, max_length=200)
    display_name: str | None = Field(None, max_length=120)
    capabilities: list[Capability] | None = Field(None, min_length=1)
    is_active: bool | None = None
    priority: int | None = Field(None, ge=1, le=10)
    timeout_seconds: int | None = Field(None, ge=1, le=600)
    token_limits: ModelTokenLimits | None = None
    embedding_dimension: int | None = Field(None, strict=True, gt=0, le=65536)

    @field_validator("name", "base_url", "model_name", mode="before")
    @classmethod
    def normalize_text(cls, value: object) -> object:
        return _strip(value)

    @field_validator("display_name", mode="before")
    @classmethod
    def normalize_display_name(cls, value: object) -> object:
        return _strip_optional(value)

    @field_validator("base_url")
    @classmethod
    def validate_base_url(cls, value: str | None) -> str | None:
        return _validate_http_url(value) if value is not None else None

    @field_validator("capabilities")
    @classmethod
    def unique_capabilities(cls, value):
        if value is not None and len(value) != len(set(value)):
            raise ValueError("Capabilities không được trùng.")
        return value


class ProviderResponse(BaseModel):
    is_connection: bool = False
    parent_id: str | None = None
    id: str
    name: str
    provider_type: str
    base_url: str
    model_name: str
    display_name: str | None = None
    capabilities: list[str]
    is_active: bool
    priority: int
    timeout_seconds: int
    token_limits: ModelTokenLimits | None = None
    capacity_status: Literal["unknown", "configured", "stale"] = "unknown"
    capacity_basis: Literal["operator_configured", "server_reported"] | None = None
    operational_budgets: dict[Capability, OperationalBudget] = Field(default_factory=dict)
    field_sources: dict[str, Literal["operator_configured", "server_reported"]] = Field(
        default_factory=dict
    )
    embedding_dimension: int | None = None
    embedding_dimension_status: Literal["unknown", "configured", "stale"] = "unknown"
    ocr_prompt_sha256: str | None = None
    reasoning: dict[str, Any] | None = None
    reasoning_status: Literal["not_configured", "server_default", "unverified", "active"] = (
        "not_configured"
    )
    created_at: datetime
    updated_at: datetime


class ReasoningPolicyUpdate(BaseModel):
    """Administrator declaration; ``verified`` means a probe confirmed the parameter."""

    model_config = ConfigDict(extra="forbid")
    policy: ReasoningPolicy


class ReasoningPolicyResponse(BaseModel):
    provider_id: str
    status: Literal["not_configured", "server_default", "unverified", "active"]
    policy: ReasoningPolicy | None = None
    effective: dict[str, Any] = Field(default_factory=dict)


class KeyCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(..., min_length=2, max_length=120)
    secret: str = Field(..., min_length=8, max_length=4096, repr=False)
    priority: int = Field(5, ge=1, le=10)

    @field_validator("name", "secret", mode="before")
    @classmethod
    def normalize_text(cls, value: object) -> object:
        return _strip(value)


class KeyRevokeRequest(BaseModel):
    reason: str | None = Field(None, max_length=512)


class KeyRotateRequest(KeyCreateRequest):
    reason: str | None = Field(None, max_length=512)


class KeyAuditResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    actor_ref: str | None
    key_id: str | None
    action: str
    reason: str | None
    created_at: datetime


class KeyResponse(BaseModel):
    model_ids: list[str] | None = None
    lease_until: datetime | None = None
    cooldown_until: datetime | None = None
    consecutive_failures: int = 0
    id: str
    provider_id: str
    name: str
    masked_hint: str
    status: str
    priority: int
    created_at: datetime
    updated_at: datetime


class DefaultsUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    chat_provider_id: str | None = Field(None, max_length=64)
    chat_model: str | None = Field(None, max_length=200)
    embedding_provider_id: str | None = Field(None, max_length=64)
    embedding_model: str | None = Field(None, max_length=200)
    rerank_provider_id: str | None = Field(None, max_length=64)
    rerank_model: str | None = Field(None, max_length=200)
    ocr_provider_id: str | None = Field(None, max_length=64)
    ocr_model: str | None = Field(None, max_length=200)
    chat_visible_provider_ids: list[str] | None = Field(None, max_length=100)


class DefaultsResponse(BaseModel):
    chat_provider_id: str | None = None
    chat_model: str | None = None
    embedding_provider_id: str | None = None
    embedding_model: str | None = None
    rerank_provider_id: str | None = None
    rerank_model: str | None = None
    ocr_provider_id: str | None = None
    ocr_model: str | None = None
    chat_visible_provider_ids: list[str] | None = None
    updated_by: str | None = None
    updated_at: datetime | None = None
    extra: dict[str, Any] = Field(default_factory=dict)


class CatalogItem(BaseModel):
    id: str
    name: str
    model_name: str
    display_name: str | None = None
    provider_type: str | None = None
    capabilities: list[str]
    default_capabilities: list[str] = Field(default_factory=list)
    chat_visible: bool = True
    token_limits: ModelTokenLimits | None = None
    capacity_status: Literal["unknown", "configured", "stale"] = "unknown"
    capacity_basis: Literal["operator_configured", "server_reported"] | None = None
    operational_budgets: dict[Capability, OperationalBudget] = Field(default_factory=dict)
    field_sources: dict[str, Literal["operator_configured", "server_reported"]] = Field(
        default_factory=dict
    )
    embedding_dimension: int | None = None
    embedding_dimension_status: Literal["unknown", "configured", "stale"] = "unknown"


class QuotaUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    monthly_token_limit: int | None = Field(None, ge=0, le=10**15)
    is_blocked: bool = False


class QuotaResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    workspace_id: str
    month_period: date
    monthly_token_limit: int | None
    tokens_used: int
    tokens_reserved: int
    is_blocked: bool
    configured: bool = True


class UsageResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    workspace_id: str
    provider_id: str
    request_id: str
    capability: str
    model_name: str
    status: str
    reserved_tokens: int
    total_tokens: int | None
    cost_usd: Decimal | None
    created_at: datetime


class ModelOpsEventResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    actor_ref: str
    action: str
    provider_id: str | None
    detail: dict[str, Any]
    created_at: datetime


class ModelUsageSummaryItem(BaseModel):
    provider_id: str
    model_name: str
    display_name: str | None = None
    connection_name: str | None = None
    capability: str
    total_tokens: int
    request_count: int
    completed_count: int
    failed_count: int
    unknown_count: int
    last_used_at: datetime | None = None


class ModelUsageSummaryResponse(BaseModel):
    days: int | None = None
    total_tokens: int
    total_requests: int
    completed_requests: int
    failed_requests: int
    unknown_requests: int
    active_models_count: int
    items: list[ModelUsageSummaryItem]


class ProviderSummaryItem(ProviderResponse):
    id: str
    name: str
    provider_type: str
    base_url: str
    model_name: str
    display_name: str | None = None
    capabilities: list[str]
    is_active: bool
    priority: int
    timeout_seconds: int
    active_keys_count: int = 0
    total_keys_count: int = 0
    last_probe_status: Literal["success", "failed", "unsupported", "untested", "stale"] = "untested"
    last_probe_at: datetime | None = None
    last_probe_latency_ms: int | None = None
