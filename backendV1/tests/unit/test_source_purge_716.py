"""Permanent deletion boundaries. Synthetic data only; no network or application DB."""

import subprocess
import sys
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from qnu.api.dependencies import get_actor, get_blob_store, get_db
from qnu.api.handlers import register_exception_handlers
from qnu.domains.identity.actor import AuthActor
from qnu.domains.knowledge.compilation.models import utcnow
from qnu.domains.lifecycle import purge, service, targets
from qnu.domains.lifecycle.models import LifecycleAction
from qnu.domains.lifecycle.purge_graph import graph_plan
from qnu.domains.lifecycle.router import router
from qnu.domains.lifecycle.schemas import AcceptRequest, ActionResponse
from qnu.platform.errors import Conflict, DependencyUnavailable


def test_standalone_worker_registers_source_purge_models():
    program = """
from qnu.workers.settings import WorkerSettings
from qnu.domains.lifecycle.purge_graph import TABLES
from qnu.platform.database import Base

assert any(job.__name__ == 'source_purge_job' for job in WorkerSettings.functions if callable(job))
missing = TABLES - Base.metadata.tables.keys()
assert not missing, sorted(missing)
"""
    result = subprocess.run(
        [sys.executable, "-X", "utf8", "-c", program],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr


def test_published_source_preview_lists_versions_without_destructive_call(monkeypatch):
    actor = AuthActor(username="synthetic-admin", actor_id="synthetic-admin")

    added = []

    def add(row):
        # Flush-time column defaults are not applied by the mocked session.
        row.progress, row.attempt_count = {}, 0
        if isinstance(row, LifecycleAction):
            added.append(row)

    db = SimpleNamespace(add=add, commit=AsyncMock())
    blob = SimpleNamespace(purge=AsyncMock(), target_hash="storage")
    source = SimpleNamespace(id="source", workspace_id="w", collection_id="c", title="Synthetic")
    monkeypatch.setattr(service, "authorize", AsyncMock())
    monkeypatch.setattr(targets, "target", AsyncMock(return_value=source))
    monkeypatch.setattr(purge, "require_not_pending", AsyncMock())
    monkeypatch.setattr(targets, "state", AsyncMock(return_value=None))
    monkeypatch.setattr(targets, "require_operation", Mock())
    monkeypatch.setattr(targets, "snapshot", AsyncMock(return_value=({}, {})))
    plan = {"graph_sha256": "graph", "objects": {}, "rows": {}}
    monkeypatch.setattr(
        purge,
        "inspect_purge",
        AsyncMock(
            return_value=(
                plan,
                {
                    "permanent": True,
                    "published_versions_to_withdraw": 1,
                    "published_version_ids": ["version"],
                    "restore_available": False,
                },
            )
        ),
    )
    app = FastAPI()
    app.include_router(router)
    register_exception_handlers(app)
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_actor] = lambda: actor
    app.dependency_overrides[get_blob_store] = lambda: blob
    with TestClient(app) as client:
        response = client.post(
            "/workspaces/w/lifecycle/previews",
            json={
                "kind": "source",
                "resource_id": "source",
                "action": "delete",
                "reason": "Synthetic deletion",
            },
        )
    assert response.status_code == 200, response.text
    assert response.json()["impact"]["published_versions_to_withdraw"] == 1
    assert response.json()["impact"]["published_version_ids"] == ["version"]
    assert len(added) == 1
    assert added[0].status == "preview"
    blob.purge.assert_not_awaited()


@pytest.mark.asyncio
async def test_accept_rechecks_publication_after_preview_before_preparing_purge(monkeypatch):
    row = SimpleNamespace(
        id="a",
        workspace_id="w",
        actor_ref="actor",
        kind="source",
        resource_id="source",
        action="delete",
        parameters={},
        reason="Synthetic",
        impact={},
        state_sha256="old",
        status="preview",
        expires_at=utcnow() + timedelta(minutes=5),
    )
    row.preview_sha256 = service.preview_hash(row)
    db = SimpleNamespace(scalar=AsyncMock(return_value=None))
    monkeypatch.setattr(service, "resolve_workspace_access", AsyncMock())
    monkeypatch.setattr(service, "detail", AsyncMock(return_value=row))
    monkeypatch.setattr(
        service,
        "inspect",
        AsyncMock(
            side_effect=Conflict(
                "Tài liệu đã phát hành sau preview.",
                code="source_publication_in_use",
            )
        ),
    )
    prepare = AsyncMock()
    monkeypatch.setattr(purge, "prepare", prepare)
    with pytest.raises(Conflict) as caught:
        await service.accept(
            db,
            None,
            None,
            None,
            AuthActor(username="actor", actor_id="actor"),
            "w",
            AcceptRequest(preview_id="a", preview_sha256=row.preview_sha256),
            "same-key",
        )
    assert caught.value.code == "source_publication_in_use"
    prepare.assert_not_awaited()


@pytest.mark.asyncio
async def test_partial_storage_failure_keeps_intent_and_same_receipt_can_resume(monkeypatch):
    plan = {**graph_plan({}), "blob_target_hash": "storage", "vector_target_hash": "vector"}
    row = SimpleNamespace(
        id="a",
        workspace_id="w",
        actor_ref="actor",
        kind="source",
        resource_id="source",
        action="delete",
        status="pending",
        error_code=None,
        phase=None,
        progress={},
        worker_id=None,
        lease_expires_at=None,
        attempt_count=0,
        last_error_at=None,
        result={
            "permanent": True,
            "_purge_plan": plan,
            "not_before": (utcnow() - timedelta(seconds=1)).isoformat(),
        },
    )

    async def scalar(statement):
        # Apply fenced UPDATE values like the database would; the row itself is state.
        for column, value in (getattr(statement, "_values", None) or {}).items():
            setattr(row, column.key, getattr(value, "value", value))
        return row

    db = SimpleNamespace(
        get=AsyncMock(return_value=row),
        scalar=scalar,
        commit=AsyncMock(),
        rollback=AsyncMock(),
    )
    monkeypatch.setattr(purge, "resolve_workspace_access", AsyncMock())
    monkeypatch.setattr(purge, "graph_for_source", AsyncMock(return_value={}))
    monkeypatch.setattr(purge, "_assert_exclusive_blobs", AsyncMock())
    monkeypatch.setattr(purge, "_delete_vectors", AsyncMock())
    files = AsyncMock(side_effect=[DependencyUnavailable("Storage offline"), None])
    monkeypatch.setattr(purge, "_delete_objects", files)
    records = AsyncMock()
    monkeypatch.setattr(purge, "delete_rows", records)
    monkeypatch.setattr(purge, "record_workspace_event", AsyncMock())
    blob, vectors = SimpleNamespace(target_hash="storage"), SimpleNamespace(target_hash="vector")
    assert await purge.execute(db, blob, vectors, "a") == "pending"
    records.assert_not_awaited()
    assert row.result["_purge_plan"] == plan
    assert await purge.execute(db, blob, vectors, "a") == "completed"
    records.assert_awaited_once()
    assert row.result["restore_available"] is False
    assert "_purge_plan" not in row.result


@pytest.mark.asyncio
async def test_purge_plan_never_deletes_a_key_outside_authorized_workspace():
    blob = SimpleNamespace(purge=AsyncMock(), exists=AsyncMock())
    with pytest.raises(Conflict) as caught:
        await purge._delete_objects(blob, {"objects": {"v1/workspaces/other/source": None}}, "w")
    assert caught.value.code == "purge_scope_invalid"
    blob.purge.assert_not_awaited()


def test_private_storage_plan_is_not_exposed_in_receipt_response():
    receipt = ActionResponse.model_construct(
        result={"permanent": True, "_purge_plan": {"objects": "private"}}
    )
    assert receipt.model_dump(include={"result"}) == {"result": {"permanent": True}}


def test_cancelled_call_can_retain_raw_within_approved_run_but_not_add_versions():
    original = {"kb_compilation_reviews": {("review",): {"id": "review"}}}
    plan = graph_plan(original)
    settled = {
        **original,
        "kb_compilation_review_artifacts": {
            ("raw",): {
                "id": "raw",
                "review_id": "review",
                "blob_key": "v1/workspaces/w/raw",
                "sha256": "sha",
            }
        },
    }
    assert "v1/workspaces/w/raw" in purge._settled_plan(plan, settled)["objects"]
    unexpected = {**settled, "kb_compiled_versions": {("version",): {"id": "version"}}}
    with pytest.raises(Conflict) as caught:
        purge._settled_plan(plan, unexpected)
    assert caught.value.code == "purge_dependency_changed"


@pytest.mark.parametrize(
    ("artifact_table", "parent_table"),
    [
        ("kb_compilation_segment_artifacts", "kb_compilation_segments"),
        ("kb_compilation_review_segment_artifacts", "kb_compilation_review_segments"),
    ],
)
def test_cancelled_segment_artifacts_stay_within_approved_parts(artifact_table, parent_table):
    parent = {parent_table: {("part",): {"id": "part"}}}
    plan = graph_plan(parent)
    raw = {
        "id": "raw",
        "segment_id": "part",
        "blob_key": "v1/workspaces/w/segments/raw",
        "sha256": "hash",
    }
    graph = {**parent, artifact_table: {("raw",): raw}}
    settled = purge._settled_plan(plan, graph)
    assert settled["objects"][raw["blob_key"]] == "hash"
    with pytest.raises(Conflict) as caught:
        purge._settled_plan(
            plan, {**parent, artifact_table: {("raw",): {**raw, "segment_id": "other"}}}
        )
    assert caught.value.code == "purge_scope_invalid"
    with pytest.raises(Conflict) as caught:
        purge._settled_plan(plan, {parent_table: {("new-part",): {"id": "new-part"}}})
    assert caught.value.code == "purge_dependency_changed"


def test_partial_output_pairs_are_purged_with_their_approved_compiler_run():
    parent = {"kb_compilation_runs": {("run",): {"id": "run"}}}
    plan = graph_plan(parent)
    output = {
        "id": "out",
        "run_id": "run",
        "draft_blob_key": "v1/workspaces/w/outputs/out/draft.json",
        "draft_sha256": "draft-hash",
        "markdown_blob_key": "v1/workspaces/w/outputs/out/markdown.md",
        "markdown_sha256": "markdown-hash",
    }
    graph = {**parent, "kb_compilation_outputs": {("out",): output}}
    settled = purge._settled_plan(plan, graph)
    assert settled["objects"] == {
        output["draft_blob_key"]: "draft-hash",
        output["markdown_blob_key"]: "markdown-hash",
    }
    with pytest.raises(Conflict) as caught:
        purge._settled_plan(
            plan, {**parent, "kb_compilation_outputs": {("out",): {**output, "run_id": "other"}}}
        )
    assert caught.value.code == "purge_scope_invalid"


@pytest.mark.asyncio
async def test_s3_purge_removes_versions_and_markers_only_for_exact_key():
    from qnu.adapters.storage.s3 import S3BlobStore

    store = object.__new__(S3BlobStore)
    store._bucket = "synthetic"
    store._client = Mock()
    store._client.get_paginator.return_value.paginate.return_value = [
        {
            "Versions": [
                {"Key": "source", "VersionId": "v1"},
                {"Key": "source-extra", "VersionId": "keep"},
            ],
            "DeleteMarkers": [{"Key": "source", "VersionId": "marker"}],
        }
    ]
    store._client.delete_objects.return_value = {}
    await store.purge("source")
    deleted = store._client.delete_objects.call_args.kwargs["Delete"]["Objects"]
    assert deleted == [
        {"Key": "source", "VersionId": "v1"},
        {"Key": "source", "VersionId": "marker"},
    ]
    store._client.get_paginator.return_value.paginate.return_value = [{}]
    await store.purge("source")
    store._client.delete_object.assert_not_called()
    assert store._client.delete_objects.call_count == 1


@pytest.mark.asyncio
async def test_worker_rechecks_actor_authority_before_any_delete(monkeypatch):
    row = SimpleNamespace(
        kind="source",
        action="delete",
        status="pending",
        workspace_id="w",
        actor_ref="actor",
        phase=None,
        progress={},
        worker_id=None,
        lease_expires_at=None,
        attempt_count=0,
        last_error_at=None,
        result={},
        error_code=None,
    )
    db = SimpleNamespace(
        get=AsyncMock(return_value=row),
        scalar=AsyncMock(return_value=row),
        rollback=AsyncMock(),
        commit=AsyncMock(),
    )
    monkeypatch.setattr(
        purge,
        "resolve_workspace_access",
        AsyncMock(side_effect=Conflict("Revoked", code="workspace_forbidden")),
    )
    objects, vectors = AsyncMock(), AsyncMock()
    monkeypatch.setattr(purge, "_delete_objects", objects)
    monkeypatch.setattr(purge, "_delete_vectors", vectors)
    assert await purge.execute(db, None, None, "a") == "pending"
    objects.assert_not_awaited()
    vectors.assert_not_awaited()


@pytest.mark.asyncio
async def test_remaining_index_gets_derived_manifest_without_reembedding(monkeypatch):
    import json

    from qnu.domains.knowledge.index import search

    run = SimpleNamespace(id="i", workspace_id="w", manifest_key="old", manifest_sha256="old-sha")
    action = SimpleNamespace(id="a", workspace_id="w", result={})
    old = {
        "inputs": [{"version_id": "removed"}, {"version_id": "kept"}],
        "chunks": [{"id": "removed-chunk"}, {"id": "kept-chunk"}],
        "config": {"sealed": True},
    }
    monkeypatch.setattr(search, "manifest", AsyncMock(return_value=old))
    db, blob = (
        SimpleNamespace(
            get=AsyncMock(return_value=action),
            scalar=AsyncMock(return_value=run),
            commit=AsyncMock(),
        ),
        SimpleNamespace(put_bytes=AsyncMock()),
    )
    graph = {
        "kb_index_inputs": {("input",): {"run_id": "i", "version_id": "removed"}},
        "kb_index_chunks": {("chunk",): {"run_id": "i", "id": "removed-chunk"}},
    }
    await purge._reseal_indexes(db, blob, graph, "a", "purge:test")
    written = json.loads(blob.put_bytes.call_args.args[1])
    assert written["inputs"] == [{"version_id": "kept"}]
    assert written["chunks"] == [{"id": "kept-chunk"}]
    assert written["purge"]["previous_manifest_sha256"] == "old-sha"
    assert run.chunks_total == 1
    assert old["chunks"] == [{"id": "removed-chunk"}, {"id": "kept-chunk"}]


@pytest.mark.asyncio
async def test_delete_rows_batches_large_tables_below_bind_limit(monkeypatch):
    from qnu.domains.lifecycle import purge_graph

    monkeypatch.setattr(purge_graph, "CHUNK_BATCH", 2)
    db = SimpleNamespace(execute=AsyncMock(), scalar=AsyncMock(return_value=None))
    plan = {
        "rows": {
            "kb_index_chunks": [{"id": f"chk_{idx}"} for idx in range(5)],
        }
    }
    await purge_graph.delete_rows(db, plan, "w")
    assert db.execute.await_count == 3


@pytest.mark.asyncio
async def test_assert_exclusive_blobs_chunks_above_postgres_bind_limit():
    from qnu.domains.lifecycle import purge_graph

    total_objects = 35_000
    keys = [f"v1/workspaces/w/c/blobs/{idx:05d}.pdf" for idx in range(total_objects)]
    plan = {
        "objects": {key: "sha" for key in keys},
        "rows": {
            "kb_source_revisions": [{"id": f"rev_{idx:05d}"} for idx in range(total_objects)],
        },
    }

    max_bind_params = 0
    queries_executed = 0

    class _ExecResult:
        def __init__(self, rows):
            self._rows = rows

        def all(self):
            return self._rows

    async def fake_execute(statement):
        nonlocal max_bind_params, queries_executed
        queries_executed += 1
        compiled = statement.compile()
        max_bind_params = max(max_bind_params, len(compiled.params))
        table_name = statement.get_final_froms()[0].name
        if table_name == "kb_source_revisions":
            bound_keys = next(iter(compiled.params.values()))
            return _ExecResult([(f"rev_{key[-9:-4]}",) for key in bound_keys])
        return _ExecResult([])

    db = SimpleNamespace(execute=fake_execute)
    await purge._assert_exclusive_blobs(db, plan)
    assert queries_executed > 0
    assert max_bind_params <= purge_graph.CHUNK_BATCH

    # Unowned row referencing an object in the final chunk still triggers purge_shared_object.
    async def shared_execute(statement):
        compiled = statement.compile()
        table_name = statement.get_final_froms()[0].name
        if table_name == "ocr_run_pages":
            bound_keys = next(iter(compiled.params.values()))
            if keys[-1] in bound_keys:
                return _ExecResult([("unowned_page",)])
        return _ExecResult([])

    with pytest.raises(Conflict) as caught:
        await purge._assert_exclusive_blobs(SimpleNamespace(execute=shared_execute), plan)
    assert caught.value.code == "purge_shared_object"


@pytest.mark.asyncio
async def test_delete_objects_streams_sha256_and_caps_concurrency():
    import asyncio
    import hashlib

    in_flight = 0
    max_in_flight = 0
    purged: list[str] = []
    get_bytes = AsyncMock(side_effect=AssertionError("get_bytes must not run when sha256_of exists"))

    async def sha256_of(key: str) -> str:
        nonlocal in_flight, max_in_flight
        in_flight += 1
        max_in_flight = max(max_in_flight, in_flight)
        await asyncio.sleep(0.01)
        in_flight -= 1
        return hashlib.sha256(key.encode()).hexdigest()

    async def do_purge(key: str) -> None:
        purged.append(key)

    blob = SimpleNamespace(
        sha256_of=sha256_of,
        get_bytes=get_bytes,
        purge=do_purge,
        exists=AsyncMock(return_value=False),
    )
    objects = {
        f"v1/workspaces/w/c/{idx}.pdf": hashlib.sha256(
            f"v1/workspaces/w/c/{idx}.pdf".encode()
        ).hexdigest()
        for idx in range(30)
    }
    await purge._delete_objects(blob, {"objects": objects}, "w")
    assert len(purged) == 30
    assert 1 < max_in_flight <= purge.PURGE_OBJECT_CONCURRENCY
    get_bytes.assert_not_awaited()


@pytest.mark.asyncio
async def test_accept_reuses_inspected_graph_for_idle_collection_purge(monkeypatch):
    workspace = SimpleNamespace(id="w", status="active")
    collection = SimpleNamespace(
        id="c",
        workspace_id="w",
        name="Kho thử nghiệm",
        status="active",
        latest_revision_no=None,
        serving_revision_no=None,
        change_sequence=0,
        last_turn_no=0,
        is_active=True,
        config={},
        input_sha256=None,
        worker_id=None,
        pending_batch=None,
        request_started_at=None,
    )
    row = SimpleNamespace(
        id="act_1",
        workspace_id="w",
        actor_ref="actor",
        kind="collection",
        resource_id="c",
        action="delete",
        parameters={},
        reason="Test",
        impact={},
        state_sha256="",
        status="preview",
        confirmed_by=None,
        expires_at=utcnow() + timedelta(minutes=5),
    )
    row.preview_sha256 = service.preview_hash(row)

    graph = {
        "kb_collections": {("c",): {"id": "c", "workspace_id": "w"}},
        "kb_sources": {},
        "kb_folders": {},
        "kb_compiled_versions": {},
        "kb_index_sync": {},
    }
    graph_calls = 0

    async def fake_graph_for_collection(db, workspace_id, collection_id, **kwargs):
        nonlocal graph_calls
        graph_calls += 1
        return {key: dict(val) for key, val in graph.items()}

    monkeypatch.setattr(purge, "graph_for_collection", fake_graph_for_collection)
    monkeypatch.setattr(purge, "collection_history_counts", AsyncMock(return_value={"conversations": 0, "answer_reviews": 0}))
    monkeypatch.setattr(purge, "require_not_pending", AsyncMock())
    monkeypatch.setattr(purge, "_checkpoint_open", AsyncMock(return_value=False))
    monkeypatch.setattr(purge, "dispatch", AsyncMock(return_value=True))
    monkeypatch.setattr(purge, "record_workspace_event", AsyncMock())
    monkeypatch.setattr(purge, "resolve_workspace_access", AsyncMock(return_value=workspace))
    monkeypatch.setattr(purge, "_refresh_collection_index_sync", AsyncMock())
    monkeypatch.setattr(purge.effects, "withdraw", AsyncMock(return_value={}))
    monkeypatch.setattr(service, "authorize", AsyncMock())
    monkeypatch.setattr(service, "resolve_workspace_access", AsyncMock(return_value=workspace))
    monkeypatch.setattr(service, "detail", AsyncMock(return_value=row))
    monkeypatch.setattr(service, "event", AsyncMock())
    monkeypatch.setattr(targets, "target", AsyncMock(return_value=collection))
    monkeypatch.setattr(targets, "state", AsyncMock(return_value=None))
    monkeypatch.setattr(targets, "require_operation", Mock())
    monkeypatch.setattr(targets, "snapshot", AsyncMock(return_value=({}, {})))

    blob = SimpleNamespace(target_hash="blob-hash")
    vectors = SimpleNamespace(target_hash="vec-hash")
    db = SimpleNamespace(
        scalar=AsyncMock(return_value=None),
        get=AsyncMock(return_value=None),
        add=Mock(),
        flush=AsyncMock(),
        commit=AsyncMock(),
    )

    _, state_hash, _ = await service.inspect(db, blob, AuthActor(username="actor", actor_id="actor"), "w", "collection", "c", "delete", {})
    row.state_sha256 = state_hash
    row.preview_sha256 = service.preview_hash(row)
    graph_calls = 0

    accepted = await service.accept(
        db,
        blob,
        vectors,
        None,
        AuthActor(username="actor", actor_id="actor"),
        "w",
        AcceptRequest(preview_id="act_1", preview_sha256=row.preview_sha256),
        "accept-key",
    )
    assert accepted.status == "pending"
    assert graph_calls == 1
    purge._refresh_collection_index_sync.assert_awaited_once()


@pytest.mark.asyncio
async def test_collection_purge_preserves_conversation_and_review_history_by_default(monkeypatch):
    from qnu.domains.lifecycle import purge_graph

    async def fake_add(db, graph, name, statement, workspace_id):
        if name == "kb_collections":
            graph[name] = {("c",): {"id": "c", "workspace_id": workspace_id}}
        else:
            graph.setdefault(name, {})
        return False

    monkeypatch.setattr(purge_graph, "_add", fake_add)
    monkeypatch.setattr(purge_graph, "_close_dependencies", AsyncMock())
    monkeypatch.setattr(purge_graph, "_add_empty_document_containers", AsyncMock())
    monkeypatch.setattr(purge_graph, "_guard_unsupported", AsyncMock())
    add_history = AsyncMock()
    add_citing_turns = AsyncMock()
    monkeypatch.setattr(purge_graph, "_add_collection_history", add_history)
    monkeypatch.setattr(purge_graph, "_add_citing_turns", add_citing_turns)

    db = SimpleNamespace(scalar=AsyncMock(return_value=None))
    graph = await purge_graph.graph_for_collection(db, "w", "c", allow_published=True)

    assert "kb_collections" in graph
    add_history.assert_not_awaited()
    add_citing_turns.assert_not_awaited()


@pytest.mark.asyncio
async def test_retained_conversation_stays_readable_after_collection_purge(monkeypatch):
    from qnu.domains.conversations import access as conv_access
    from qnu.domains.conversations import history as conv_history
    from qnu.domains.knowledge.compilation.models import utcnow as now_utc
    from qnu.platform.errors import EntityNotFound

    conv = SimpleNamespace(
        id="cnv_1",
        workspace_id="w",
        collection_id="deleted_col",
        assistant_id="ast_1",
    )
    db = SimpleNamespace(scalar=AsyncMock(return_value=conv))
    monkeypatch.setattr(conv_access, "resolve_workspace_access", AsyncMock())
    monkeypatch.setattr(conv_access, "require_available", AsyncMock())
    load_collection = AsyncMock(side_effect=EntityNotFound("Không tìm thấy kho.", code="collection_not_found"))
    monkeypatch.setattr(conv_access, "load_collection", load_collection)

    # Read access does not require the deleted collection to still exist.
    found = await conv_access.owned(db, AuthActor(username="u", actor_id="u"), "w", "cnv_1")
    assert found is conv
    load_collection.assert_not_awaited()

    # Writing a new turn requires the live collection and keeps the 404/collection_not_found contract.
    with pytest.raises(EntityNotFound) as caught:
        await conv_access.owned(
            db, AuthActor(username="u", actor_id="u"), "w", "cnv_1", require_collection=True
        )
    assert caught.value.code == "collection_not_found"
    assert caught.value.status_code == 404
    assert "tạo hội thoại mới" in str(caught.value)

    # Historical turn revalidation degrades cleanly to unavailable instead of 404.
    turn = SimpleNamespace(
        id="trn_1",
        conversation_id="cnv_1",
        turn_no=1,
        question="Hỏi?",
        resolved_question="Hỏi?",
        history_turn_ids=[],
        status="completed",
        error_code=None,
        rewrite_trace=None,
        created_at=now_utc(),
        finished_at=now_utc(),
        feedback=None,
        result={
            "id": "ans_1",
            "status": "answered",
            "answer": "Đáp.",
            "index_run_id": "idx_1",
            "generation": 1,
            "sources": [
                {
                    "kind": "chunk",
                    "chunk_id": "chk_1",
                    "document_id": "doc_1",
                    "version_id": "ver_1",
                    "publication_decision_id": "pub_1",
                    "evidence_id": "E1",
                    "score": 0.9,
                    "title": "Doc",
                    "text": "text",
                    "citations": {},
                    "structure": {},
                }
            ],
            "trace": {"prompt_version": "v1", "retrieval": {}},
        },
    )
    monkeypatch.setattr(
        conv_history,
        "_revalidate",
        AsyncMock(side_effect=EntityNotFound("Không tìm thấy kho.", code="collection_not_found")),
    )
    rendered = await conv_history.readable(
        db, None, None, AuthActor(username="u", actor_id="u"), turn, None
    )
    assert rendered.source_status == "unavailable"
    assert rendered.result is None


def test_verified_entries_and_write_normalization_handle_negative_zero():
    import json
    import math

    from qnu.domains.knowledge.compilation.artifacts import (
        normalize_negative_zero_vector,
        normalize_raw_embedding_body,
    )
    from qnu.domains.knowledge.publication.evidence import digest

    raw_bytes = b'{"data":[{"index":0,"embedding":[0.5,-0.0,-0.25]}]}'
    normalized_bytes = normalize_raw_embedding_body(raw_bytes)
    assert b"-0.0" not in normalized_bytes
    normalized_vec = normalize_negative_zero_vector([0.5, -0.0, -0.25])
    assert math.copysign(1.0, normalized_vec[1]) > 0
    assert json.loads(normalized_bytes)["data"][0]["embedding"] == normalized_vec

    # Unchanged raw payloads stay byte-identical.
    clean_bytes = b'{"data":[{"index":0,"embedding":[0.5,0.0,-0.25]}]}'
    assert normalize_raw_embedding_body(clean_bytes) is clean_bytes

    # Existing stored raw embeddings with -0.0 verify cleanly against JSONB-normalized manifests.
    sealed_chunks = {"chk_1": {"vector_sha256": digest([0.5, 0.0, -0.25])}}
    entries = purge._verified_entries(
        {"data": [{"index": 0, "embedding": [0.5, -0.0, -0.25]}]},
        ["chk_1"],
        sealed_chunks,
        digest,
    )
    assert math.copysign(1.0, entries[0]["embedding"][1]) > 0

    # Real float differences must still fail closed.
    with pytest.raises(Conflict) as caught:
        purge._verified_entries(
            {"data": [{"index": 0, "embedding": [0.5, 0.001, -0.25]}]},
            ["chk_1"],
            sealed_chunks,
            digest,
        )
    assert caught.value.code == "purge_index_mapping_unverified"


@pytest.mark.asyncio
async def test_delete_assistant_chunks_conversation_ids_below_bind_limit(monkeypatch):
    from qnu.domains.assistants import service as assistant_service
    from qnu.domains.lifecycle import purge_graph

    monkeypatch.setattr(purge_graph, "CHUNK_BATCH", 2)
    monkeypatch.setattr(assistant_service, "resolve_workspace_access", AsyncMock())
    monkeypatch.setattr(assistant_service, "cancel_related_jobs", AsyncMock(return_value=0))
    monkeypatch.setattr(assistant_service, "record_workspace_event", AsyncMock())

    assistant_row = SimpleNamespace(id="ast_1", workspace_id="w", revision=1, collection_id="c")
    executed_tables: list[str] = []

    async def fake_execute(statement):
        executed_tables.append(statement.table.name)
        return SimpleNamespace(rowcount=2)

    db = SimpleNamespace(
        scalar=AsyncMock(return_value=assistant_row),
        scalars=AsyncMock(return_value=SimpleNamespace(all=lambda: ["cnv_1", "cnv_2", "cnv_3", "cnv_4", "cnv_5"])),
        execute=fake_execute,
        delete=AsyncMock(),
        commit=AsyncMock(),
    )

    result = await assistant_service.delete_assistant(
        db, AuthActor(username="admin", actor_id="admin"), "w", "ast_1"
    )
    assert executed_tables.count("chat_turns") == 3
    assert executed_tables.count("resource_lifecycle_states") == 4
    assert result["turns_deleted"] == 6


@pytest.mark.asyncio
async def test_delete_rows_handles_self_referential_compilation_tables(monkeypatch):
    from qnu.domains.lifecycle import purge_graph

    monkeypatch.setattr(purge_graph, "CHUNK_BATCH", 2)
    remaining = [True, False, False]

    async def fake_scalar(_statement):
        return "cmp_1" if (remaining.pop(0) if remaining else False) else None

    db = SimpleNamespace(
        execute=AsyncMock(return_value=SimpleNamespace(rowcount=2)),
        scalar=fake_scalar,
    )
    plan = {
        "rows": {
            "kb_compilation_runs": [{"id": f"cmp_{idx}"} for idx in range(3)],
        }
    }
    await purge_graph.delete_rows(db, plan, "w")
    assert db.execute.await_count == 2


def test_purge_approval_digest_ignores_worker_churn_but_catches_scope_changes():
    base_state = {
        "lifecycle": ("active", 1),
        "jobs": [("ocr", "ocr_1", "running")],
        "versions": [("ver_pub", 1, "published"), ("ver_draft", 1, "draft")],
        "purge_graph_sha256": "graph_v1",
    }
    base_impact = {
        "sources_to_delete": 2,
        "folders_to_delete": 1,
        "published_version_ids": ["ver_pub"],
        "published_versions_to_withdraw": 1,
        "jobs_to_cancel": 1,
        "files_to_delete": 10,
        "compiled_versions_to_delete": 2,
        "blob_target_hash": "storage",
    }
    base_plan = {
        "graph_sha256": "graph_v1",
        "rows": {
            "kb_collections": [{"id": "col_1"}],
            "kb_folders": [{"id": "fld_1"}],
            "kb_sources": [{"id": "src_1"}, {"id": "src_2"}],
            "kb_source_revisions": [{"id": "rev_1"}, {"id": "rev_2"}],
            "ocr_run_pages": [{"id": "page_1"}],
        },
    }

    first = service._purge_approval_digest(base_state, base_impact, base_plan)

    # Background worker writes new OCR pages, new draft version, and finishes a job.
    churn_state = {
        **base_state,
        "jobs": [("compiler", "cmp_1", "running")],
        "versions": [
            ("ver_pub", 1, "published"),
            ("ver_draft", 1, "draft"),
            ("ver_draft_2", 1, "draft"),
        ],
        "purge_graph_sha256": "graph_v2",
    }
    churn_impact = {
        **base_impact,
        "jobs_to_cancel": 2,
        "files_to_delete": 18,
        "compiled_versions_to_delete": 3,
    }
    churn_plan = {
        "graph_sha256": "graph_v2",
        "rows": {
            **base_plan["rows"],
            "ocr_run_pages": [{"id": "page_1"}, {"id": "page_2"}],
        },
    }
    assert service._purge_approval_digest(churn_state, churn_impact, churn_plan) == first

    # Uploading a new source or publishing a version MUST invalidate the preview.
    new_source_plan = {
        **base_plan,
        "rows": {
            **base_plan["rows"],
            "kb_sources": [{"id": "src_1"}, {"id": "src_2"}, {"id": "src_3"}],
        },
    }
    assert service._purge_approval_digest(base_state, base_impact, new_source_plan) != first

    new_pub_state = {
        **base_state,
        "versions": [("ver_pub", 1, "published"), ("ver_draft", 2, "published")],
    }
    assert service._purge_approval_digest(new_pub_state, base_impact, base_plan) != first
