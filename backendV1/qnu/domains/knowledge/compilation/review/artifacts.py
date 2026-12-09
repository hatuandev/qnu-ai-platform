"""Review outputs stay immutable and separate from original compiler artifacts."""

from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession

from qnu.domains.knowledge.compilation.artifact_store import (
    find_artifact,
    read_immutable_artifact,
    store_immutable_artifact,
)
from qnu.domains.knowledge.compilation.review.models import (
    CompilationReview,
    CompilationReviewSegment,
    CompilationReviewSegmentArtifact,
    ReviewArtifact,
)
from qnu.ports.blob_store import BlobStore

TYPES = {
    "input_snapshot": "application/json",
    "raw_response": "application/octet-stream",
    "report_json": "application/json",
    "markdown": "text/markdown; charset=utf-8",
    "segment_manifest": "application/json",
}

SEGMENT_TYPES = {
    "raw_response": "application/octet-stream",
    "assessment_json": "application/json",
    "markdown": "text/markdown; charset=utf-8",
}


async def store(
    db: AsyncSession, blob: BlobStore, row: CompilationReview, kind: str, payload: bytes
) -> ReviewArtifact:
    return await store_immutable_artifact(
        db,
        blob,
        model=ReviewArtifact,
        parent_col=ReviewArtifact.review_id,
        parent_field="review_id",
        parent_id=row.id,
        id_prefix="rva",
        kind=kind,
        payload=payload,
        blob_key_template=f"v1/workspaces/{row.workspace_id}/compilation-review/{row.id}/{kind}/{{sha}}",
        content_type=TYPES[kind],
        conflict_message="Artifact review đã có nội dung khác.",
        conflict_code="compilation_review_artifact_conflict",
        store_error_message="Không lưu được đầy đủ artifact review.",
        verify_readback=True,
    )


async def read(
    db: AsyncSession, blob: BlobStore, row: CompilationReview, kind: str
) -> tuple[ReviewArtifact, bytes]:
    return await read_immutable_artifact(
        db,
        blob,
        model=ReviewArtifact,
        parent_col=ReviewArtifact.review_id,
        parent_id=row.id,
        kind=kind,
        not_found_message="Chưa có artifact review.",
        not_found_code="compilation_review_artifact_missing",
        read_error_message="Không đọc được artifact review.",
        read_error_code="storage_unavailable",
        mismatch_message="Artifact review không khớp hash.",
        mismatch_code="compilation_review_artifact_integrity",
    )


async def segment_artifact(
    db: AsyncSession, segment_id: str, kind: str
) -> CompilationReviewSegmentArtifact | None:
    return await find_artifact(
        db,
        CompilationReviewSegmentArtifact,
        CompilationReviewSegmentArtifact.segment_id,
        segment_id,
        kind,
    )


async def store_segment(
    db: AsyncSession,
    blob: BlobStore,
    row: CompilationReview,
    segment: CompilationReviewSegment,
    kind: str,
    payload: bytes,
) -> CompilationReviewSegmentArtifact:
    return await store_immutable_artifact(
        db,
        blob,
        model=CompilationReviewSegmentArtifact,
        parent_col=CompilationReviewSegmentArtifact.segment_id,
        parent_field="segment_id",
        parent_id=segment.id,
        id_prefix="rva",
        kind=kind,
        payload=payload,
        blob_key_template=(
            f"v1/workspaces/{row.workspace_id}/compilation-review/{row.id}/segments/"
            f"{segment.segment_index:04d}/{kind}/{{sha}}"
        ),
        content_type=SEGMENT_TYPES[kind],
        conflict_message="Artifact phần review đã có nội dung khác.",
        conflict_code="compilation_review_segment_artifact_conflict",
        store_error_message="Không lưu được đầy đủ artifact phần review.",
        verify_readback=True,
    )


async def read_segment(
    db: AsyncSession,
    blob: BlobStore,
    segment: CompilationReviewSegment,
    kind: str,
) -> tuple[CompilationReviewSegmentArtifact, bytes]:
    return await read_immutable_artifact(
        db,
        blob,
        model=CompilationReviewSegmentArtifact,
        parent_col=CompilationReviewSegmentArtifact.segment_id,
        parent_id=segment.id,
        kind=kind,
        not_found_message="Chưa có artifact phần review.",
        not_found_code="compilation_review_segment_artifact_missing",
        read_error_message="Không đọc được artifact phần review.",
        read_error_code="storage_unavailable",
        mismatch_message="Artifact phần review không khớp hash.",
        mismatch_code="compilation_review_segment_artifact_integrity",
    )
