"""Content-addressed draft storage through the existing BlobStore port."""

from __future__ import annotations

import json
import math

from sqlalchemy.ext.asyncio import AsyncSession

from qnu.domains.knowledge.compilation.artifact_store import (
    find_artifact,
    read_immutable_artifact,
    store_immutable_artifact,
)
from qnu.domains.knowledge.compilation.models import (
    CompilationArtifact,
    CompilationRun,
    CompilationSegment,
    CompilationSegmentArtifact,
)
from qnu.ports.blob_store import BlobStore

TYPES = {
    "input_snapshot": ("json", "application/json"),
    "raw_response": ("bin", "application/octet-stream"),
    "draft_json": ("json", "application/json"),
    "markdown": ("md", "text/markdown; charset=utf-8"),
    "segment_manifest": ("json", "application/json"),
}

SEGMENT_TYPES = {
    "markdown": ("md", "text/markdown; charset=utf-8"),
    "raw_response": ("bin", "application/octet-stream"),
    "draft_json": ("json", "application/json"),
}


def json_bytes(value: object) -> bytes:
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode("utf-8")


def normalize_negative_zero_vector(values: list) -> list:
    """Canonicalize IEEE-754 -0.0 to 0.0 so JSON payloads match PostgreSQL JSONB."""
    return [
        0.0 if isinstance(v, float) and v == 0.0 and math.copysign(1.0, v) < 0 else v
        for v in values
    ]


def normalize_raw_embedding_body(raw_body: bytes) -> bytes:
    """Normalize -0.0 inside raw embedding response JSON before persisting to storage."""
    if b"-0.0" not in raw_body:
        return raw_body
    try:
        parsed = json.loads(raw_body)
    except ValueError:
        return raw_body
    rows = parsed.get("data") if isinstance(parsed, dict) else None
    if not isinstance(rows, list):
        return raw_body
    changed = False
    for item in rows:
        embedding = item.get("embedding") if isinstance(item, dict) else None
        if isinstance(embedding, list):
            normalized = normalize_negative_zero_vector(embedding)
            if any(
                math.copysign(1.0, a) != math.copysign(1.0, b)
                for a, b in zip(embedding, normalized, strict=True)
                if isinstance(a, float) and isinstance(b, float)
            ):
                item["embedding"] = normalized
                changed = True
    if not changed:
        return raw_body
    return json.dumps(parsed, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


async def artifact(db: AsyncSession, run_id: str, kind: str) -> CompilationArtifact | None:
    return await find_artifact(db, CompilationArtifact, CompilationArtifact.run_id, run_id, kind)


async def store(
    db: AsyncSession,
    blob: BlobStore,
    run: CompilationRun,
    kind: str,
    payload: bytes,
) -> CompilationArtifact:
    extension, content_type = TYPES[kind]
    return await store_immutable_artifact(
        db,
        blob,
        model=CompilationArtifact,
        parent_col=CompilationArtifact.run_id,
        parent_field="run_id",
        parent_id=run.id,
        id_prefix="cart",
        kind=kind,
        payload=payload,
        blob_key_template=(
            f"v1/workspaces/{run.workspace_id}/compilation/{run.id}/{kind}/{{sha}}.{extension}"
        ),
        content_type=content_type,
        conflict_message="Artifact Compiler đã có nội dung khác.",
        conflict_code="compilation_artifact_conflict",
        store_error_message="Không lưu được artifact Compiler.",
        verify_readback=False,
    )


async def read(
    db: AsyncSession,
    blob: BlobStore,
    run: CompilationRun,
    kind: str,
) -> tuple[CompilationArtifact, bytes]:
    return await read_immutable_artifact(
        db,
        blob,
        model=CompilationArtifact,
        parent_col=CompilationArtifact.run_id,
        parent_id=run.id,
        kind=kind,
        not_found_message="Chưa có artifact Compiler.",
        not_found_code="compilation_artifact_not_found",
        read_error_message="Không đọc được artifact Compiler.",
        read_error_code="compilation_artifact_missing",
        mismatch_message="Artifact Compiler không khớp checksum.",
        mismatch_code="compilation_artifact_mismatch",
    )


async def segment_artifact(
    db: AsyncSession, segment_id: str, kind: str
) -> CompilationSegmentArtifact | None:
    return await find_artifact(
        db, CompilationSegmentArtifact, CompilationSegmentArtifact.segment_id, segment_id, kind
    )


async def store_segment(
    db: AsyncSession,
    blob: BlobStore,
    run: CompilationRun,
    segment: CompilationSegment,
    kind: str,
    payload: bytes,
) -> CompilationSegmentArtifact:
    """Immutable per-part artifact; a retried part may only reuse identical bytes."""
    extension, content_type = SEGMENT_TYPES[kind]
    return await store_immutable_artifact(
        db,
        blob,
        model=CompilationSegmentArtifact,
        parent_col=CompilationSegmentArtifact.segment_id,
        parent_field="segment_id",
        parent_id=segment.id,
        id_prefix="cart",
        kind=kind,
        payload=payload,
        blob_key_template=(
            f"v1/workspaces/{run.workspace_id}/compilation/{run.id}/segments/"
            f"{segment.segment_index:04d}/{kind}/{{sha}}.{extension}"
        ),
        content_type=content_type,
        conflict_message="Artifact phần biên soạn đã có nội dung khác.",
        conflict_code="compilation_segment_artifact_conflict",
        store_error_message="Không lưu được artifact phần biên soạn.",
        verify_readback=True,
    )


async def read_segment(
    db: AsyncSession,
    blob: BlobStore,
    segment: CompilationSegment,
    kind: str,
) -> tuple[CompilationSegmentArtifact, bytes]:
    return await read_immutable_artifact(
        db,
        blob,
        model=CompilationSegmentArtifact,
        parent_col=CompilationSegmentArtifact.segment_id,
        parent_id=segment.id,
        kind=kind,
        not_found_message="Chưa có artifact của phần biên soạn.",
        not_found_code="compilation_segment_artifact_not_found",
        read_error_message="Không đọc được artifact phần biên soạn.",
        read_error_code="compilation_segment_artifact_missing",
        mismatch_message="Artifact phần biên soạn không khớp checksum.",
        mismatch_code="compilation_segment_artifact_mismatch",
    )
