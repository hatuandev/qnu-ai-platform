"""In-memory bounded LRU cache for immutable artifacts, canonical JSON, and version bundles.

Provides sub-millisecond repeated reading for compiled documents, canonical OCR structures,
and immutable revisions while bounding memory consumption. Thread-safe and async-safe.
Invalidation occurs naturally as keys include immutable content hashes (sha256).
"""

from __future__ import annotations

import threading
from collections import OrderedDict
from typing import Any


class BoundedLRUCache:
    """Thread-safe bounded Least Recently Used (LRU) memory cache."""

    def __init__(self, maxsize: int = 64) -> None:
        self.maxsize = maxsize
        self._cache: OrderedDict[Any, Any] = OrderedDict()
        self._lock = threading.Lock()

    def get(self, key: Any) -> Any | None:
        with self._lock:
            if key not in self._cache:
                return None
            self._cache.move_to_end(key)
            return self._cache[key]

    def set(self, key: Any, value: Any) -> None:
        with self._lock:
            if key in self._cache:
                self._cache.move_to_end(key)
            self._cache[key] = value
            if len(self._cache) > self.maxsize:
                self._cache.popitem(last=False)

    def clear(self) -> None:
        with self._lock:
            self._cache.clear()

    def __len__(self) -> int:
        with self._lock:
            return len(self._cache)

    def stats(self) -> dict[str, int]:
        with self._lock:
            return {"size": len(self._cache), "maxsize": self.maxsize}


# Specialized bounded caches for knowledge artifacts (sized to avoid LRU thrashing on 100+ doc collections)
CANONICAL_JSON_CACHE = BoundedLRUCache(maxsize=256)
ARTIFACT_PAYLOAD_CACHE = BoundedLRUCache(maxsize=512)
REVISION_PAYLOAD_CACHE = BoundedLRUCache(maxsize=32)
REVISION_VERIFIED_CACHE = BoundedLRUCache(maxsize=1024)
VERSION_BUNDLE_CACHE = BoundedLRUCache(maxsize=256)
INDEX_MANIFEST_CACHE = BoundedLRUCache(maxsize=64)
MANIFEST_CHUNKS_MAP_CACHE = BoundedLRUCache(maxsize=64)
VERIFIED_STRUCTURES_CACHE = BoundedLRUCache(maxsize=128)
CONTEXT_CHUNKS_CACHE = BoundedLRUCache(maxsize=128)
STRUCTURE_RECORDS_CACHE = BoundedLRUCache(maxsize=128)
BUNDLE_PASSAGES_CACHE = BoundedLRUCache(maxsize=256)
VALIDATED_BUNDLE_ANNOTATIONS_CACHE = BoundedLRUCache(maxsize=512)
TABLE_DEPENDENCIES_CACHE = BoundedLRUCache(maxsize=256)
CATALOG_SUMMARY_CACHE = BoundedLRUCache(maxsize=128)


def get_index_manifest(manifest_key: str, sha256: str) -> dict | None:
    return INDEX_MANIFEST_CACHE.get((manifest_key, sha256))


def set_index_manifest(manifest_key: str, sha256: str, data: dict) -> None:
    INDEX_MANIFEST_CACHE.set((manifest_key, sha256), data)


def get_manifest_chunks_map(run_id: str, manifest_sha256: str | None, index_manifest: dict) -> dict:
    if not manifest_sha256:
        return {c["id"]: c for c in index_manifest["chunks"]}
    key = (run_id, manifest_sha256)
    cached = MANIFEST_CHUNKS_MAP_CACHE.get(key)
    if cached is not None:
        return cached
    mapping = {c["id"]: c for c in index_manifest["chunks"]}
    MANIFEST_CHUNKS_MAP_CACHE.set(key, mapping)
    return mapping


def get_verified_structures(
    run_id: str,
    manifest_sha256: str | None,
    allowed_ids: tuple[str, ...],
    fingerprint: tuple[int, str],
) -> tuple[list[dict], str] | None:
    if not manifest_sha256:
        return None
    return VERIFIED_STRUCTURES_CACHE.get((run_id, manifest_sha256, allowed_ids, fingerprint))


def set_verified_structures(
    run_id: str,
    manifest_sha256: str | None,
    allowed_ids: tuple[str, ...],
    fingerprint: tuple[int, str],
    structures: list[dict],
    catalog_sha256: str,
) -> None:
    if not manifest_sha256:
        return
    VERIFIED_STRUCTURES_CACHE.set(
        (run_id, manifest_sha256, allowed_ids, fingerprint), (structures, catalog_sha256)
    )


def get_context_chunks(run_id: str, manifest_sha256: str | None, input_id: str) -> Any | None:
    if not manifest_sha256:
        return None
    return CONTEXT_CHUNKS_CACHE.get((run_id, manifest_sha256, input_id))


def set_context_chunks(
    run_id: str, manifest_sha256: str | None, input_id: str, value: Any
) -> None:
    if not manifest_sha256:
        return
    CONTEXT_CHUNKS_CACHE.set((run_id, manifest_sha256, input_id), value)


def get_structure_records(key: tuple) -> list[dict] | None:
    return STRUCTURE_RECORDS_CACHE.get(key)


def set_structure_records(key: tuple, records: list[dict]) -> None:
    STRUCTURE_RECORDS_CACHE.set(key, records)


def get_bundle_passages_index(bundle_sha256: str) -> dict[str, tuple[str, int]] | None:
    return BUNDLE_PASSAGES_CACHE.get(bundle_sha256)


def set_bundle_passages_index(bundle_sha256: str, index: dict[str, tuple[str, int]]) -> None:
    BUNDLE_PASSAGES_CACHE.set(bundle_sha256, index)


def get_validated_bundle_annotations(
    bundle_id: int, bundle_sha256: str, registered_sha256: str
) -> bool:
    return bool(
        VALIDATED_BUNDLE_ANNOTATIONS_CACHE.get((bundle_id, bundle_sha256, registered_sha256))
    )


def set_validated_bundle_annotations(
    bundle_id: int, bundle_sha256: str, registered_sha256: str
) -> None:
    VALIDATED_BUNDLE_ANNOTATIONS_CACHE.set((bundle_id, bundle_sha256, registered_sha256), True)


def get_table_dependencies(bundle_id: int, bundle_sha256: str) -> dict[str, dict] | None:
    return TABLE_DEPENDENCIES_CACHE.get((bundle_id, bundle_sha256))


def set_table_dependencies(
    bundle_id: int, bundle_sha256: str, dependencies_map: dict[str, dict]
) -> None:
    TABLE_DEPENDENCIES_CACHE.set((bundle_id, bundle_sha256), dependencies_map)


def get_catalog_summary(catalog_sha256: str) -> Any | None:
    return CATALOG_SUMMARY_CACHE.get(catalog_sha256)


def set_catalog_summary(catalog_sha256: str, summary: Any) -> None:
    CATALOG_SUMMARY_CACHE.set(catalog_sha256, summary)


def get_canonical_json(run_id: str, sha256: str) -> dict | None:
    return CANONICAL_JSON_CACHE.get((run_id, sha256))


def set_canonical_json(run_id: str, sha256: str, data: dict) -> None:
    CANONICAL_JSON_CACHE.set((run_id, sha256), data)


def get_artifact_payload(blob_key: str, sha256: str) -> bytes | None:
    return ARTIFACT_PAYLOAD_CACHE.get((blob_key, sha256))


def set_artifact_payload(blob_key: str, sha256: str, payload: bytes) -> None:
    ARTIFACT_PAYLOAD_CACHE.set((blob_key, sha256), payload)


def get_revision_bytes(storage_key: str, sha256: str) -> bytes | None:
    return REVISION_PAYLOAD_CACHE.get((storage_key, sha256))


def set_revision_bytes(storage_key: str, sha256: str, payload: bytes) -> None:
    REVISION_PAYLOAD_CACHE.set((storage_key, sha256), payload)


def is_revision_verified(storage_key: str, size_bytes: int, sha256: str) -> bool:
    return bool(REVISION_VERIFIED_CACHE.get((storage_key, size_bytes, sha256)))


def set_revision_verified(storage_key: str, size_bytes: int, sha256: str) -> None:
    REVISION_VERIFIED_CACHE.set((storage_key, size_bytes, sha256), True)


def get_version_bundle(run_id: str, input_sha256: str) -> Any | None:
    return VERSION_BUNDLE_CACHE.get((run_id, input_sha256))


def set_version_bundle(run_id: str, input_sha256: str, bundle: Any) -> None:
    VERSION_BUNDLE_CACHE.set((run_id, input_sha256), bundle)


def clear_all_artifact_caches() -> None:
    CANONICAL_JSON_CACHE.clear()
    ARTIFACT_PAYLOAD_CACHE.clear()
    REVISION_PAYLOAD_CACHE.clear()
    REVISION_VERIFIED_CACHE.clear()
    VERSION_BUNDLE_CACHE.clear()
    INDEX_MANIFEST_CACHE.clear()
    MANIFEST_CHUNKS_MAP_CACHE.clear()
    VERIFIED_STRUCTURES_CACHE.clear()
    CONTEXT_CHUNKS_CACHE.clear()
    STRUCTURE_RECORDS_CACHE.clear()
    BUNDLE_PASSAGES_CACHE.clear()
    VALIDATED_BUNDLE_ANNOTATIONS_CACHE.clear()
    TABLE_DEPENDENCIES_CACHE.clear()
    CATALOG_SUMMARY_CACHE.clear()
