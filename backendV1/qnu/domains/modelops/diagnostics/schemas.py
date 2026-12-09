from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from qnu.ports.provider_diagnostics import DiagnosticKind, DiscoveredModel


class ProbeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    capability: Literal["chat", "embedding", "rerank", "ocr"]


class DiagnosticCheck(BaseModel):
    id: str
    key_id: str | None = None
    kind: DiagnosticKind
    outcome: Literal["ok", "failed", "unsupported"]
    configuration_status: Literal["current", "stale"] = "current"
    tested_at: datetime
    latency_ms: int | None = None
    code: str
    detail: str
    http_status: int | None = None
    retry_after: datetime | None = None
    requested_model: str
    observed_model: str | None = None
    observed_dimension: int | None = None
    total_tokens: int | None = None
    models: list[str] = Field(default_factory=list)
    model_metadata: list[DiscoveredModel] = Field(default_factory=list)


class ObservedOutputLimit(BaseModel):
    """Runtime evidence for one exact target; never a declared capacity."""

    endpoint: str
    model_name: str
    max_output_tokens: int
    observed_at: datetime
    expires_at: datetime
    source: Literal["observed"] = "observed"
    configuration_status: Literal["current", "stale"] = "current"


class ProviderDiagnostics(BaseModel):
    provider_id: str
    configured_active: bool
    checks: list[DiagnosticCheck] = Field(default_factory=list)
    observed_output_limits: list[ObservedOutputLimit] = Field(default_factory=list)


class PlaygroundRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    capability: Literal["chat", "embedding", "rerank", "ocr"]
    prompt: str | None = Field(None, min_length=1, max_length=4000)
    test_json_schema: bool = False
    texts: list[str] | None = Field(None, min_length=1, max_length=8)
    query: str | None = Field(None, min_length=1, max_length=1000)
    documents: list[str] | None = Field(None, min_length=1, max_length=10)
    max_output_tokens: int = Field(256, ge=16, le=2048)


class RerankPreviewItem(BaseModel):
    index: int
    score: float
    document: str


class PlaygroundResponse(BaseModel):
    ok: bool
    capability: Literal["chat", "embedding", "rerank", "ocr"]
    protocol: str
    requested_model: str
    observed_model: str | None = None
    latency_ms: int
    detail: str
    content: str | None = None
    json_schema_tested: bool = False
    json_schema_valid: bool | None = None
    json_schema_error: str | None = None
    parsed_json: dict | None = None
    observed_dimension: int | None = None
    vector_preview: list[float] = Field(default_factory=list)
    rerank_results: list[RerankPreviewItem] = Field(default_factory=list)
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    total_tokens: int | None = None
