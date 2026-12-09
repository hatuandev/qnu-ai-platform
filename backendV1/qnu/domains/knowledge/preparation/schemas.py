"""Request and read contracts for preparation intents."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class PreparationRequest(BaseModel):
    """Automatic preparation is the main flow; the server picks the permitted policy.

    A normal caller sends only the document identity and an idempotency key. The
    explicit ``source`` and ``ai`` modes remain for known edit paths, while the
    advanced compiler API keeps its own multi-run and review controls.
    """

    model_config = ConfigDict(extra="forbid")
    mode: Literal["source", "ai", "auto"] = "auto"
    revision_id: str | None = Field(None, min_length=1, max_length=64)
    ocr_run_id: str | None = Field(None, min_length=1, max_length=64)
    text_version: Annotated[int, Field(strict=True, ge=0)] = 0
    topic: str | None = Field(None, max_length=2000)
    provider_id: str | None = Field(None, min_length=1, max_length=64)
    max_output_tokens: int | None = Field(None, strict=True, gt=0)
    force: bool = Field(False, strict=True)

    @field_validator("topic", mode="before")
    @classmethod
    def strip_topic(cls, value):
        return value.strip() if isinstance(value, str) else value

    @model_validator(mode="after")
    def coherent_mode(self):
        if self.mode == "source" and (self.provider_id or self.max_output_tokens is not None):
            raise ValueError("Chế độ giữ nguyên nguồn không nhận tùy chọn sinh văn bản bằng AI.")
        if self.mode == "auto" and (self.provider_id or self.max_output_tokens is not None):
            raise ValueError("Chế độ tự động tự chọn model, không nhận tùy chọn thủ công.")
        if self.text_version > 0 and not self.ocr_run_id:
            raise ValueError("Bản văn bản đã sửa phải chỉ rõ lượt đọc nội dung đã lưu.")
        if self.force and (self.ocr_run_id or self.text_version > 0):
            raise ValueError("Làm mới từ đầu không dùng lại lượt đọc nội dung cũ.")
        return self


class PreparationPolicyView(BaseModel):
    """Safe explanation of the pinned automatic policy; never a credential or endpoint."""

    model_config = ConfigDict(extra="ignore")
    version: str
    supplement: str
    reason: str | None = None


PREPARATION_STEPS = {
    "queued": "Đã nhận yêu cầu",
    "waiting_ocr": "Đang đọc nội dung",
    "compiling": "Đang biên soạn",
    "ready": "Đã chuẩn bị xong",
    "failed": "Xử lý lỗi",
    "uncertain": "Chưa xác định kết quả",
    "cancelled": "Đã dừng xử lý",
}


class PreparationResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    workspace_id: str
    collection_id: str
    source_id: str
    revision_id: str
    revision_no: int
    revision_sha256: str
    mode: str
    status: str
    topic: str
    text_version: int
    text_version_id: str | None
    text_canonical_sha256: str | None
    provider_id: str | None
    max_output_tokens: int | None
    ocr_run_id: str | None
    compilation_run_id: str | None
    error_code: str | None
    created_at: datetime
    updated_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    step: str | None = None
    policy: PreparationPolicyView | None = None
    reused: bool = False


def preparation_response(row) -> PreparationResponse:
    config = row.config or {}
    policy = config.get("policy")
    response = PreparationResponse.model_validate(row)
    return response.model_copy(
        update={
            "policy": PreparationPolicyView.model_validate(policy) if policy else None,
            "reused": bool(config.get("reused")),
            "step": PREPARATION_STEPS.get(row.status, row.status),
        }
    )


class PreparationCreated(BaseModel):
    intent: PreparationResponse
    created: bool
    dispatched: bool


class PreparationBatchStatusRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    intent_ids: list[Annotated[str, Field(min_length=1, max_length=64)]] = Field(
        min_length=1, max_length=100
    )


class PreparationOcrProgress(BaseModel):
    pages_done: int
    pages_total: int | None
    pagination: Literal["page", "document"] = "page"


class PreparationCompilationProgress(BaseModel):
    completed: int
    total: int
    segmented: bool = False
    elapsed_seconds: float | None = None


class PreparationBatchStatusItem(BaseModel):
    intent: PreparationResponse
    ocr_progress: PreparationOcrProgress | None = None
    compilation_progress: PreparationCompilationProgress | None = None


class PreparationBatchStatusResponse(BaseModel):
    items: list[PreparationBatchStatusItem]
