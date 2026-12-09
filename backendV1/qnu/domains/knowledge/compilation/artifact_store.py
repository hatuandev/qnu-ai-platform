"""Shared content-addressed immutable artifact storage for Compilation and Review."""

from __future__ import annotations

import hashlib
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from qnu.domains.ocr.ids import new_id
from qnu.platform.errors import Conflict, DependencyUnavailable, EntityNotFound
from qnu.ports.blob_store import BlobStore


async def find_artifact[T](
    db: AsyncSession,
    model: type[T],
    parent_col: Any,
    parent_id: str,
    kind: str,
) -> T | None:
    return await db.scalar(
        select(model).where(parent_col == parent_id, model.kind == kind)  # type: ignore[attr-defined]
    )


async def store_immutable_artifact[T](
    db: AsyncSession,
    blob: BlobStore,
    *,
    model: type[T],
    parent_col: Any,
    parent_field: str,
    parent_id: str,
    id_prefix: str,
    kind: str,
    payload: bytes,
    blob_key_template: str,
    content_type: str,
    conflict_message: str,
    conflict_code: str,
    store_error_message: str,
    verify_readback: bool = True,
) -> T:
    """Persist one immutable artifact by SHA-256; retries may reuse identical bytes only."""
    sha = hashlib.sha256(payload).hexdigest()
    existing = await find_artifact(db, model, parent_col, parent_id, kind)
    if existing is not None:
        if existing.sha256 != sha:  # type: ignore[attr-defined]
            raise Conflict(conflict_message, code=conflict_code)
        return existing
    key = blob_key_template.format(sha=sha)
    try:
        await blob.put_bytes(key, payload, content_type)
        if verify_readback:
            saved = await blob.get_bytes(key)
            if saved != payload:
                raise ValueError("readback mismatch")
    except Exception as exc:
        raise DependencyUnavailable(store_error_message, code="storage_unavailable") from exc
    row = model(
        id=new_id(id_prefix),
        **{parent_field: parent_id},
        kind=kind,
        blob_key=key,
        sha256=sha,
        size_bytes=len(payload),
        content_type=content_type,
    )
    db.add(row)
    await db.flush()
    return row


async def read_immutable_artifact[T](
    db: AsyncSession,
    blob: BlobStore,
    *,
    model: type[T],
    parent_col: Any,
    parent_id: str,
    kind: str,
    not_found_message: str,
    not_found_code: str,
    read_error_message: str,
    read_error_code: str,
    mismatch_message: str,
    mismatch_code: str,
) -> tuple[T, bytes]:
    """Read one immutable artifact and verify both byte length and SHA-256."""
    row = await find_artifact(db, model, parent_col, parent_id, kind)
    if row is None:
        raise EntityNotFound(not_found_message, code=not_found_code)
    try:
        payload = await blob.get_bytes(row.blob_key)  # type: ignore[attr-defined]
    except Exception as exc:
        raise DependencyUnavailable(read_error_message, code=read_error_code) from exc
    if (
        len(payload) != row.size_bytes  # type: ignore[attr-defined]
        or hashlib.sha256(payload).hexdigest() != row.sha256  # type: ignore[attr-defined]
    ):
        raise DependencyUnavailable(mismatch_message, code=mismatch_code)
    return row, payload
