"""Unit tests for portable OCR bundle (.zip) v2 export and verified import."""

from __future__ import annotations

import hashlib
import io
import json
import zipfile
from types import SimpleNamespace

import pytest

from qnu.domains.knowledge.public_api import RevisionScope
from qnu.domains.ocr import exports as ocr_exports
from qnu.domains.ocr.artifacts.canonical import render_markdown
from qnu.domains.ocr.models import OcrProcessingRun, OcrRunArtifact
from qnu.domains.ocr.review.models import SpellingReview, SpellingRun, TextVersion
from qnu.platform.errors import AppException, Conflict


def _sample_canonical(
    *,
    source_sha: str,
    text: str,
    ws_id: str = "ws_local",
    run_id: str = "ocr_local",
    image_sha: str | None = None,
) -> dict:
    blocks: list[dict] = [
        {
            "evidence_id": "ev_p001_b001",
            "order": 1,
            "type": "text",
            "text": text,
            "bbox": {"x0": 0.1, "y0": 0.1, "x1": 0.9, "y1": 0.2},
            "bbox_unit": "normalized_0_1",
        }
    ]
    evidence: dict[str, dict] = {
        "ev_p001_b001": {
            "kind": "block",
            "page": 1,
            "path": "pages[0].blocks[0]",
            "artifact": "canonical_json",
        }
    }
    if image_sha is not None:
        blocks.append(
            {
                "evidence_id": "ev_p001_b002",
                "order": 2,
                "type": "figure",
                "text": "",
                "bbox": {"x0": 0.1, "y0": 0.3, "x1": 0.5, "y1": 0.6},
                "bbox_unit": "normalized_0_1",
                "image": {
                    "asset_no": 1,
                    "filename": "images/0001.png",
                    "content_type": "image/png",
                    "sha256": image_sha,
                },
            }
        )
        evidence["ev_p001_b002"] = {
            "kind": "block",
            "page": 1,
            "path": "pages[0].blocks[1]",
            "artifact": "canonical_json",
        }
    return {
        "schema_version": "qnu.ocr.canonical/v1",
        "identity": {
            "workspace_id": ws_id,
            "collection_id": "col_local",
            "source_id": "src_local",
            "revision_id": "rev_local",
            "revision_no": 1,
            "source_sha256": source_sha,
            "run_id": run_id,
            "generation": 1,
        },
        "processing": {"processor_version": "test"},
        "pages": [
            {
                "page_number": 1,
                "status": "completed",
                "image": {
                    "sha256": None,
                    "width": None,
                    "height": None,
                    "ink_ratio": None,
                },
                "blocks": blocks,
            }
        ],
        "evidence": evidence,
        "limits": {"max_pages": 100},
        "unknowns": [],
    }


class _MemoryBlobStore:
    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}

    async def put_bytes(self, key: str, data: bytes, content_type: str) -> None:
        self.objects[key] = data

    async def get_bytes(self, key: str) -> bytes:
        return self.objects[key]


class _FakeImportDB:
    def __init__(self) -> None:
        self.added: list[object] = []
        self.committed = False
        self._scalar_calls = 0

    def add(self, obj: object) -> None:
        self.added.append(obj)

    async def flush(self) -> None:
        return None

    async def commit(self) -> None:
        self.committed = True

    async def scalar(self, _stmt):
        # 1st call: active_run check -> None; 2nd call: max(generation) -> 0
        self._scalar_calls += 1
        if self._scalar_calls == 1:
            return None
        return 0

    async def scalars(self, _stmt):
        artifacts = [obj for obj in self.added if isinstance(obj, OcrRunArtifact)]

        class _Res:
            def all(self):
                return artifacts

        return _Res()


def _make_v2_bundle(
    *,
    source_sha: str,
    raw_doc: dict,
    reviewed_doc: dict | None = None,
    spelling_reviewed: bool = True,
    image_bytes: bytes | None = None,
    images_included: bool = True,
) -> bytes:
    raw_bytes = (json.dumps(raw_doc, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode(
        "utf-8"
    )
    raw_md = render_markdown(raw_doc).encode("utf-8")
    files = [("document.json", raw_bytes), ("document.md", raw_md)]
    manifest = {
        "bundle_format": ocr_exports.BUNDLE_FORMAT,
        "source_sha256": source_sha,
        "document_sha256": hashlib.sha256(raw_bytes).hexdigest(),
        "markdown_sha256": hashlib.sha256(raw_md).hexdigest(),
        "pages_total": 1,
        "has_reviewed_text": reviewed_doc is not None,
        "reviewed_version": 1 if reviewed_doc is not None else 0,
        "reviewed_document_sha256": None,
        "reviewed_markdown_sha256": None,
        "spelling_reviewed": spelling_reviewed,
        "spelling_change_count": 1 if reviewed_doc is not None else 0,
        "changes": [{"evidence_id": "ev_p001_b001", "before": "urom", "after": "ươm"}]
        if reviewed_doc is not None
        else [],
        "images_included": images_included,
        "images": [],
    }
    if reviewed_doc is not None:
        rev_bytes = (
            json.dumps(reviewed_doc, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
        ).encode("utf-8")
        rev_md = render_markdown(reviewed_doc).encode("utf-8")
        files.append(("reviewed_document.json", rev_bytes))
        files.append(("reviewed_document.md", rev_md))
        manifest["reviewed_document_sha256"] = hashlib.sha256(rev_bytes).hexdigest()
        manifest["reviewed_markdown_sha256"] = hashlib.sha256(rev_md).hexdigest()
    if image_bytes is not None:
        files.append(("images/0001.png", image_bytes))
        manifest["images"].append(
            {
                "asset_no": 1,
                "filename": "images/0001.png",
                "content_type": "image/png",
                "sha256": hashlib.sha256(image_bytes).hexdigest(),
            }
        )
    files.append(
        (
            "manifest.json",
            (json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode(
                "utf-8"
            ),
        )
    )
    return ocr_exports._zip(files)


def _server_scope(source_sha: str) -> RevisionScope:
    return RevisionScope(
        workspace_id="ws_server",
        collection_id="col_server",
        source_id="src_server",
        revision_id="rev_server",
        revision_no=1,
        file_name="doc.pdf",
        content_type="application/pdf",
        size_bytes=1234,
        sha256=source_sha,
        storage_key="v1/workspaces/ws_server/sources/doc.pdf",
    )


@pytest.mark.asyncio
async def test_import_bundle_v2_rebinds_identity_preserves_raw_and_creates_reviewed_version(
    monkeypatch,
):
    source_sha = hashlib.sha256(b"same-pdf-bytes").hexdigest()
    img_bytes = b"\x89PNG\r\n\x1a\nfake-png"
    img_sha = hashlib.sha256(img_bytes).hexdigest()
    raw_doc = _sample_canonical(
        source_sha=source_sha, text="Khoi nghiep urom tao 2026.", image_sha=img_sha
    )
    rev_doc = _sample_canonical(
        source_sha=source_sha, text="Khoi nghiep ươm tao 2026.", image_sha=img_sha
    )
    bundle_bytes = _make_v2_bundle(
        source_sha=source_sha,
        raw_doc=raw_doc,
        reviewed_doc=rev_doc,
        spelling_reviewed=True,
        image_bytes=img_bytes,
    )

    import inspect

    from qnu.domains.workspaces.public_api import record_workspace_event

    events: list[str] = []
    real_sig = inspect.signature(record_workspace_event)

    async def _fake_record_event(*args, **kwargs):
        real_sig.bind(*args, **kwargs)
        events.append(kwargs["action"])

    monkeypatch.setattr(ocr_exports, "record_workspace_event", _fake_record_event)
    db = _FakeImportDB()
    blob = _MemoryBlobStore()
    actor = SimpleNamespace(
        actor_id="user:admin",
        authenticated=True,
        subject="user:admin",
        email="admin@qnu.edu.vn",
    )

    res = await ocr_exports.import_bundle(
        db,
        blob,
        actor,
        _server_scope(source_sha),
        bundle_bytes,
        idempotency_key="idem-test-1",
    )

    assert db.committed is True
    assert res.run.status == "completed"
    assert res.run.workspace_id == "ws_server"
    assert res.run.generation == 1
    assert res.imported_reviewed_text is True
    assert res.text_version == 1
    assert res.spelling_reviewed is True
    assert res.images_imported == 1
    assert events == ["ocr.bundle_imported"]

    # Verify raw canonical_json preserved original "urom" AND rebound identity to ws_server
    runs = [o for o in db.added if isinstance(o, OcrProcessingRun)]
    arts = [o for o in db.added if isinstance(o, OcrRunArtifact)]
    text_vers = [o for o in db.added if isinstance(o, TextVersion)]
    spl_runs = [o for o in db.added if isinstance(o, SpellingRun)]
    spl_revs = [o for o in db.added if isinstance(o, SpellingReview)]
    assert len(runs) == 1
    assert {a.kind for a in arts} == {"canonical_json", "markdown", "embedded_image", "manifest"}
    assert len(text_vers) == 1
    assert len(spl_runs) == 1
    assert spl_runs[0].trace["scope"] == "full"
    assert spl_runs[0].trace["total_evidence_count"] == len(spl_runs[0].checked_evidence_ids)
    assert len(spl_revs) == 1
    assert len(spl_runs) == 1
    assert len(spl_revs) == 1

    raw_art = next(a for a in arts if a.kind == "canonical_json")
    stored_raw = json.loads(blob.objects[raw_art.blob_key])
    assert stored_raw["identity"]["workspace_id"] == "ws_server"
    assert stored_raw["identity"]["run_id"] == res.run.id
    assert "urom" in stored_raw["pages"][0]["blocks"][0]["text"]

    stored_rev = json.loads(blob.objects[text_vers[0].document_key])
    assert stored_rev["identity"]["workspace_id"] == "ws_server"
    assert "ươm" in stored_rev["pages"][0]["blocks"][0]["text"]
    assert "ươm" in blob.objects[text_vers[0].markdown_key].decode("utf-8")


@pytest.mark.asyncio
async def test_import_bundle_rejects_mismatched_source_tampered_json_and_zip_slip():
    source_sha = hashlib.sha256(b"pdf-a").hexdigest()
    other_sha = hashlib.sha256(b"pdf-b").hexdigest()
    raw_doc = _sample_canonical(source_sha=source_sha, text="Khoi nghiep urom tao.")
    bundle_bytes = _make_v2_bundle(source_sha=source_sha, raw_doc=raw_doc, spelling_reviewed=False)

    db = _FakeImportDB()
    blob = _MemoryBlobStore()
    actor = SimpleNamespace(
        actor_id="user:admin",
        authenticated=True,
        subject="user:admin",
        email="admin@qnu.edu.vn",
    )

    # 1. Source SHA-256 mismatch -> 409 Conflict
    with pytest.raises(Conflict) as exc_mismatch:
        await ocr_exports.import_bundle(db, blob, actor, _server_scope(other_sha), bundle_bytes)
    assert exc_mismatch.value.code == "bundle_source_mismatch"

    # 2. Tampered document.json -> 422 bundle_integrity_failed
    tampered = io.BytesIO()
    with (
        zipfile.ZipFile(io.BytesIO(bundle_bytes), "r") as zin,
        zipfile.ZipFile(tampered, "w", compression=zipfile.ZIP_DEFLATED) as zout,
    ):
        for name in zin.namelist():
            data = zin.read(name)
            if name == "document.json":
                data = data.replace(b"urom", b"hack")
            zout.writestr(name, data)
    with pytest.raises(AppException) as exc_tamper:
        await ocr_exports.import_bundle(
            db, blob, actor, _server_scope(source_sha), tampered.getvalue()
        )
    assert exc_tamper.value.code == "bundle_integrity_failed"

    # 3. Zip-slip path traversal -> 422 bundle_invalid
    slip = io.BytesIO()
    with zipfile.ZipFile(slip, "w") as zslip:
        zslip.writestr("../evil.txt", b"boom")
    with pytest.raises(AppException) as exc_slip:
        await ocr_exports.import_bundle(db, blob, actor, _server_scope(source_sha), slip.getvalue())
    assert exc_slip.value.code == "bundle_invalid"


@pytest.mark.asyncio
async def test_import_lightweight_bundle_without_images_succeeds(monkeypatch):
    source_sha = hashlib.sha256(b"scanned-pdf-122p").hexdigest()
    img_sha = hashlib.sha256(b"full-page-scan-jpeg").hexdigest()
    raw_doc = _sample_canonical(
        source_sha=source_sha, text="Khoi nghiep urom tao 2026.", image_sha=img_sha
    )
    rev_doc = _sample_canonical(
        source_sha=source_sha, text="Khoi nghiep ươm tao 2026.", image_sha=img_sha
    )
    bundle_bytes = _make_v2_bundle(
        source_sha=source_sha,
        raw_doc=raw_doc,
        reviewed_doc=rev_doc,
        spelling_reviewed=True,
        image_bytes=None,
        images_included=False,
    )

    async def _noop_event(*args, **kwargs):
        return None

    monkeypatch.setattr(ocr_exports, "record_workspace_event", _noop_event)
    db = _FakeImportDB()
    blob = _MemoryBlobStore()
    actor = SimpleNamespace(
        actor_id="user:admin",
        authenticated=True,
        subject="user:admin",
        email="admin@qnu.edu.vn",
    )

    res = await ocr_exports.import_bundle(db, blob, actor, _server_scope(source_sha), bundle_bytes)
    assert db.committed is True
    assert res.imported_reviewed_text is True
    assert res.spelling_reviewed is True
    assert res.images_imported == 0
    arts = [o for o in db.added if isinstance(o, OcrRunArtifact)]
    assert {a.kind for a in arts} == {"canonical_json", "markdown", "manifest"}


@pytest.mark.asyncio
async def test_imported_bundle_spelling_status_complete_and_distinct_compile_reuse_key(
    monkeypatch,
):
    from datetime import UTC, datetime

    from qnu.domains.knowledge.preparation import plan as preparation_plan
    from qnu.domains.knowledge.sources.review_overview import spelling_status

    source_sha = hashlib.sha256(b"doc-381-bytes").hexdigest()
    raw_doc = _sample_canonical(source_sha=source_sha, text="Thong tu urom 2026.", image_sha=None)
    rev_doc = _sample_canonical(source_sha=source_sha, text="Thong tu ươm 2026.", image_sha=None)
    bundle_bytes = _make_v2_bundle(
        source_sha=source_sha,
        raw_doc=raw_doc,
        reviewed_doc=rev_doc,
        spelling_reviewed=True,
        image_bytes=None,
        images_included=False,
    )

    async def _noop_event(*args, **kwargs):
        return None

    monkeypatch.setattr(ocr_exports, "record_workspace_event", _noop_event)
    db = _FakeImportDB()
    blob = _MemoryBlobStore()
    actor = SimpleNamespace(
        actor_id="user:admin",
        authenticated=True,
        subject="user:admin",
        email="admin@qnu.edu.vn",
    )

    res = await ocr_exports.import_bundle(db, blob, actor, _server_scope(source_sha), bundle_bytes)
    spl_run = next(o for o in db.added if isinstance(o, SpellingRun))
    spl_rev = next(o for o in db.added if isinstance(o, SpellingReview))
    text_ver = next(o for o in db.added if isinstance(o, TextVersion))

    # 1. Collection review_overview must classify imported spelling review as "complete" (not "partial")
    check_row = SimpleNamespace(
        pass_number=spl_run.pass_number,
        total_passes=spl_run.total_passes,
        status=spl_run.status,
        expires_at=spl_run.expires_at,
        scope=spl_run.trace.get("scope"),
        total=spl_run.trace.get("total_evidence_count"),
        checked=len(spl_run.checked_evidence_ids),
        suggestions=len(spl_run.suggestions),
        ignored=0,
        reviewed=spl_rev.id is not None,
    )
    status_label, pending = spelling_status([check_row], datetime.now(UTC))
    assert status_label == "complete"
    assert pending == 0

    # 2. Preparation reuse_key for the imported run must differ from an older OCR run so compilation runs fresh
    old_run = SimpleNamespace(id="ocr_old_13", config_fingerprint="old_fp")
    intent_old = SimpleNamespace(
        workspace_id="ws_server",
        collection_id="col_server",
        source_id="src_server",
        revision_id="rev_server",
        revision_sha256=source_sha,
        text_version=0,
        text_version_id=None,
        text_canonical_sha256=None,
        topic="381",
        provider_id=None,
        config={"policy": {"version": 1, "supplement": "disabled"}},
    )
    intent_new = SimpleNamespace(
        workspace_id="ws_server",
        collection_id="col_server",
        source_id="src_server",
        revision_id="rev_server",
        revision_sha256=source_sha,
        text_version=text_ver.version,
        text_version_id=text_ver.id,
        text_canonical_sha256=text_ver.canonical_sha256,
        topic="381",
        provider_id=None,
        config={"policy": {"version": 1, "supplement": "disabled"}},
    )
    assert preparation_plan.reuse_key(intent_old, old_run) != preparation_plan.reuse_key(
        intent_new, res.run
    )
