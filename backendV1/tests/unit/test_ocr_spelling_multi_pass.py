"""Unit tests for Multi-Pass Async OCR spelling check and publication gates."""

from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from pydantic import ValidationError

from qnu.domains.identity.actor import AuthActor
from qnu.domains.knowledge.publication import decisions
from qnu.domains.knowledge.publication.schemas import PreviewRequest
from qnu.domains.modelops.capacity.schemas import ModelTokenLimits, RequestTokenBudget
from qnu.domains.modelops.document_processing import DocumentGroup, GroupModel
from qnu.domains.modelops.public_api import ChatRuntime
from qnu.domains.ocr.review import automatic, defaults, detection
from qnu.domains.ocr.review.models import SpellingDisposition, SpellingRun
from qnu.domains.ocr.review.schemas import DetectionResponse, IgnoredSuggestion, Suggestion
from qnu.platform.errors import Conflict


@pytest.mark.asyncio
async def test_multi_pass_disposition_inheritance():
    """Ignored suggestions in parent pass are automatically inherited by child pass."""
    db = AsyncMock()

    # db.execute for parent_run_ids query
    execute_result = MagicMock()
    execute_result.all.return_value = [("child_run_1", "parent_run_1")]
    db.execute.return_value = execute_result

    # db.scalars for SpellingDisposition query
    disp_parent = SpellingDisposition(
        id="d1",
        check_id="parent_run_1",
        evidence_id="ev_01",
        span_start=10,
        span_end=20,
    )
    disp_child = SpellingDisposition(
        id="d2",
        check_id="child_run_1",
        evidence_id="ev_02",
        span_start=30,
        span_end=40,
    )
    scalars_result = MagicMock()
    scalars_result.all.return_value = [disp_parent, disp_child]
    db.scalars.return_value = scalars_result

    ignored_map = await detection.ignored_suggestions(db, ["child_run_1"])

    assert "child_run_1" in ignored_map
    items = ignored_map["child_run_1"]
    spans = {(it.evidence_id, it.start, it.end) for it in items}
    # Both parent and child dispositions must be present in child's ignored set
    assert ("ev_01", 10, 20) in spans
    assert ("ev_02", 30, 40) in spans


@pytest.mark.asyncio
async def test_multi_pass_aggregate_merges_and_deduplicates():
    """Pass 2 aggregate merges suggestions from Pass 1, removes duplicates and ignored spans."""
    db = AsyncMock()

    parent_pass1 = SpellingRun(
        id="pass1_id",
        canonical_sha256="hash_abc",
        suggestions=[
            {
                "evidence_id": "ev_01",
                "start": 0,
                "end": 5,
                "original": "toa nha",
                "replacement": "tòa nhà",
                "reason": "Lỗi dấu",
                "pass_number": 1,
            },
            {
                "evidence_id": "ev_02",
                "start": 10,
                "end": 15,
                "original": "chu ky",
                "replacement": "chữ ký",
                "reason": "Lỗi dấu",
                "pass_number": 1,
            },
            {
                "evidence_id": "ev_ign",
                "start": 0,
                "end": 3,
                "original": "qnu",
                "replacement": "QNU",
                "reason": "Viết hoa tên viết tắt",
                "pass_number": 1,
            },
        ],
    )
    db.get.return_value = parent_pass1

    current_pass2 = SpellingRun(
        id="pass2_id",
        pass_number=2,
        parent_run_id="pass1_id",
        canonical_sha256="hash_abc",
        checked_evidence_ids=[],
        suggestions=[],
        trace={},
    )

    positions = {"ev_01": 0, "ev_02": 1, "ev_03": 2, "ev_ign": 3}

    now = datetime.now(UTC)
    # Pass 2 detection returns:
    # 1. Duplicate of ev_02 span (10, 15)
    # 2. Re-occurrence of ignored span (ev_ign, 0, 3)
    # 3. New suggestion on ev_03
    raw_results = [
        DetectionResponse(
            id="det_1",
            status="completed",
            version=0,
            canonical_sha256="hash_abc",
            checked_evidence_ids=["ev_02", "ev_03", "ev_ign"],
            suggestions=[
                Suggestion(
                    evidence_id="ev_02",
                    start=10,
                    end=15,
                    original="chu ky",
                    replacement="chữ ký",
                    reason="Lỗi dấu",
                ),
                Suggestion(
                    evidence_id="ev_ign",
                    start=0,
                    end=3,
                    original="qnu",
                    replacement="QNU",
                    reason="Viết hoa tên viết tắt",
                ),
                Suggestion(
                    evidence_id="ev_03",
                    start=20,
                    end=30,
                    original="chuong trinh",
                    replacement="chương trình",
                    reason="Thiếu dấu tiếng Việt",
                ),
            ],
            withheld_suggestions=[],
            rejected_suggestions=[],
            error_code=None,
            usage_id=None,
            created_at=now,
        )
    ]

    with patch(
        "qnu.domains.ocr.review.detection.ignored_suggestions",
        return_value={"pass1_id": [IgnoredSuggestion(evidence_id="ev_ign", start=0, end=3)]},
    ):
        await automatic._aggregate(db, current_pass2, raw_results, positions)

    # Ignored span must be excluded
    s_keys = [(s["evidence_id"], s["start"], s["end"]) for s in current_pass2.suggestions]
    assert ("ev_ign", 0, 3) not in s_keys

    # Must contain ev_01 (from pass 1), ev_02 (from pass 1, not duplicated), and ev_03 (new in pass 2)
    assert ("ev_01", 0, 5) in s_keys
    assert ("ev_02", 10, 15) in s_keys
    assert ("ev_03", 20, 30) in s_keys
    assert len(current_pass2.suggestions) == 3

    # Check pass numbers
    pass_map = {s["evidence_id"]: s.get("pass_number") for s in current_pass2.suggestions}
    assert pass_map["ev_01"] == 1
    assert pass_map["ev_02"] == 1
    assert pass_map["ev_03"] == 2


@pytest.mark.asyncio
async def test_multi_pass_stops_on_hash_mismatch():
    """Pass k stops early with hash_mismatch_stopped if text was modified since parent pass."""
    db = AsyncMock()
    db.add = MagicMock()
    blob = AsyncMock()
    chat = AsyncMock()
    actor = AuthActor(
        actor_type="user",
        actor_id="user_1",
        username="test_user",
        system_role="admin",
        permissions=frozenset(),
        active_role="admin",
    )
    run = SimpleNamespace(
        id="ocr_run_1",
        workspace_id="ws_1",
        collection_id="col_1",
        source_id="src_1",
        revision_id="rev_1",
    )

    doc = SimpleNamespace(version=0, canonical_sha256="new_hash_modified", units=[])
    parent_pass1 = SpellingRun(
        id="pass1_id",
        canonical_sha256="old_hash_original",
    )
    db.get.return_value = parent_pass1

    with (
        patch("qnu.domains.ocr.review.service.authorize", return_value=None),
        patch("qnu.domains.ocr.review.service.load_review", return_value=(doc, {})),
    ):
        status, check_id = await automatic.review_document(
            db,
            blob,
            chat,
            actor,
            run,
            version=0,
            pass_number=2,
            parent_run_id="pass1_id",
        )

    assert status == "hash_mismatch_stopped"
    assert check_id is None


@pytest.mark.asyncio
async def test_spelling_reconcile_recovers_missing_passes():
    """Reconcile discovers missing Pass 1 and missing Pass 2 jobs."""
    from qnu.workers.tasks import ocr

    db = AsyncMock()
    container = SimpleNamespace(job_queue=AsyncMock())
    container.job_queue.enqueue.return_value = True

    # 1. Pass 1 missing: 1 OCR run finished without any spelling run
    # 2. Pass 2 missing: 1 SpellingRun completed at Pass 1, total_passes=2, but no Pass 2 exists
    scalars_mock = MagicMock()
    # First call for pass1_missing, second call for pass1_completed
    scalars_mock.all.side_effect = [
        ["ocr_run_without_pass1"],
        [
            SpellingRun(
                id="pass1_run_id",
                run_id="ocr_run_with_pass1_only",
                version=0,
                pass_number=1,
                total_passes=2,
                canonical_sha256="hash_123",
                batch_group_id="bg_123",
            )
        ],
        [],
    ]
    db.scalars.return_value = scalars_mock

    # db.scalar for has_pass2 check returns None (no pass 2 found)
    db.scalar.return_value = None

    context = {"container": container}
    with patch("qnu.workers.tasks.ocr.AsyncSessionFactory") as session_maker:
        session_maker.return_value.__aenter__.return_value = db
        requeued = await ocr.spelling_reconcile(context)

    assert requeued == 2
    assert container.job_queue.enqueue.call_count == 2

    # Check Pass 1 enqueue args
    call_p1 = container.job_queue.enqueue.call_args_list[0]
    assert call_p1.args[0] == "spelling_check_job"
    assert call_p1.args[1] == "ocr_run_without_pass1"
    assert call_p1.args[5] == 1  # pass_number = 1

    # Check Pass 2 enqueue args
    call_p2 = container.job_queue.enqueue.call_args_list[1]
    assert call_p2.args[0] == "spelling_check_job"
    assert call_p2.args[1] == "ocr_run_with_pass1_only"
    assert call_p2.args[5] == 2  # pass_number = 2
    assert call_p2.args[6] == "pass1_run_id"  # parent_run_id
    assert call_p2.args[7] == "bg_123"  # batch_group_id


@pytest.mark.asyncio
async def test_spelling_reconcile_recovers_stale_running_force_rerun():
    """Reconcile recovers stale 'running' document runs (including force Pass 2) past expires_at."""
    from datetime import timedelta

    from qnu.workers.tasks import ocr

    db = AsyncMock()
    container = SimpleNamespace(job_queue=AsyncMock())
    container.job_queue.enqueue.return_value = True

    stale_parent = SpellingRun(
        id="spl_stale_p2",
        run_id="ocr_force_363",
        version=0,
        pass_number=2,
        total_passes=2,
        parent_run_id="spl_p1_done",
        batch_group_id="spl_p1_done",
        canonical_sha256="hash_363",
        status="running",
        idempotency_key="auto:spl:document:ocr_force_363:0:p2:v10:force:spl_old:re_1",
        trace={"automatic_document": False},
        expires_at=datetime.now(UTC) - timedelta(minutes=5),
    )
    stuck_child = SpellingRun(
        id="spl_child_stuck",
        run_id="ocr_force_363",
        version=0,
        pass_number=2,
        total_passes=2,
        usage_id="use_stuck_1",
        status="running",
        trace={"automatic_parent": "spl_stale_p2"},
    )

    scalars_mock = MagicMock()
    scalars_mock.all.side_effect = [
        [],  # 1. pass1_missing
        [],  # 2. pass_completed
        [stale_parent],  # 3. stale_parents
        [stuck_child],  # 4. stuck_children
    ]
    db.scalars.return_value = scalars_mock

    with (
        patch("qnu.workers.tasks.ocr.AsyncSessionFactory") as session_maker,
        patch("qnu.workers.tasks.ocr.usage_service.settle", AsyncMock()) as settle_mock,
    ):
        session_maker.return_value.__aenter__.return_value = db
        requeued = await ocr.spelling_reconcile({"container": container})

    assert requeued == 1
    assert stale_parent.status == "uncertain"
    assert stale_parent.error_code == "ocr_spelling_interrupted"
    assert stuck_child.status == "uncertain"
    settle_mock.assert_awaited_once_with(db, "use_stuck_1", total_tokens=None, failed=True)
    db.commit.assert_awaited_once()
    call = container.job_queue.enqueue.call_args
    assert call.args == (
        "spelling_check_job",
        "ocr_force_363",
        0,
        True,
        False,
        2,
        "spl_p1_done",
        "spl_p1_done",
    )
    assert ":p2:recover-stale:" in call.kwargs["job_id"]


@pytest.mark.asyncio
async def test_publication_gate_blocks_and_allows_with_confirmation():
    """Publication review gate blocks when multi-pass is in progress, unless explicitly confirmed."""
    db = AsyncMock()
    db.add = MagicMock()
    blob = AsyncMock()
    actor = AuthActor(
        actor_type="user",
        actor_id="approver_1",
        username="approver",
        system_role="admin",
        permissions=frozenset(),
        active_role="admin",
    )

    doc = SimpleNamespace(id="doc_1", status="approved", change_sequence=1)
    target_version = SimpleNamespace(
        id="ver_1",
        status="compiled",
        compilation_run_id="comp_1",
        bundle_sha256="a" * 64,
        state_version=1,
    )

    with (
        patch("qnu.domains.knowledge.publication.decisions.authorize", return_value=None),
        patch("qnu.domains.knowledge.publication.decisions.document", return_value=doc),
        patch("qnu.domains.knowledge.publication.decisions.version", return_value=target_version),
        patch("qnu.domains.knowledge.publication.decisions.transition", return_value=None),
        patch(
            "qnu.domains.knowledge.publication.review_gate.material",
            return_value={
                "review_id": "rev_gate_1",
                "spelling_in_progress": True,
                "spelling_details": {
                    "pass_number": 2,
                    "total_passes": 2,
                    "pass_name": "context_terminology",
                    "check_id": "sp_chk_2",
                },
            },
        ),
        patch(
            "qnu.domains.knowledge.publication.review_gate.acknowledge",
            return_value={"confirmed_reviewed": True},
        ),
        patch(
            "qnu.domains.knowledge.publication.decisions.load_bundle",
            return_value=SimpleNamespace(target=target_version, manifest={}),
        ),
        patch("qnu.domains.knowledge.publication.decisions.assert_pinned", return_value=None),
        patch("qnu.domains.knowledge.publication.decisions.active_version", return_value=None),
    ):
        # 1. Without confirmation -> Conflict (publication_spelling_in_progress)
        req_unconfirmed = PreviewRequest(
            action="approve",
            reason="Ready to approve",
            confirm_spelling_in_progress=False,
            review_ack={
                "review_id": "rev_gate_1",
                "report_sha256": "0" * 64,
                "confirmed_reviewed": True,
            },
        )
        with pytest.raises(Conflict) as exc_info:
            await decisions.create_preview(
                db,
                blob,
                actor,
                "ws_1",
                "col_1",
                "doc_1",
                "ver_1",
                req_unconfirmed,
            )
        assert exc_info.value.code == "publication_spelling_in_progress"
        assert "Lượt 2/2: context_terminology" in str(exc_info.value)

        # 2. With confirmation -> passes gate
        req_confirmed = PreviewRequest(
            action="approve",
            reason="Approving despite spelling in progress",
            confirm_spelling_in_progress=True,
            review_ack={
                "review_id": "rev_gate_1",
                "report_sha256": "0" * 64,
                "confirmed_reviewed": True,
            },
        )
        preview = await decisions.create_preview(
            db,
            blob,
            actor,
            "ws_1",
            "col_1",
            "doc_1",
            "ver_1",
            req_confirmed,
        )
        assert preview.version_id == "ver_1"
        assert preview.action == "approve"
        assert preview.review_ack == {"confirmed_reviewed": True}


def test_spelling_defaults_total_passes_validation():
    """total_passes must be between 1 and 4."""
    for valid in (1, 2, 3, 4):
        policy = defaults.SpellingDefaults(total_passes=valid)
        assert policy.total_passes == valid

    for invalid in (0, 5, -1, 10):
        with pytest.raises(ValidationError):
            defaults.SpellingDefaults(total_passes=invalid)


def test_plan_batches_with_integer_min_available_envelope():
    """plan_batches accepts an int limits representing minimum available tokens across models."""
    from qnu.domains.ocr.review.schemas import TextUnit

    rows = {
        f"ev_{i:02d}": TextUnit(
            evidence_id=f"ev_{i:02d}",
            page=1,
            kind="paragraph",
            text="Nội dung văn bản dài mẫu để tính dung lượng batch " * 10,
            original_text="",
            bbox={},
        )
        for i in range(10)
    }
    canonical = {
        "pages": [
            {
                "page_number": 1,
                "blocks": [{"evidence_id": k, "type": "paragraph", "text": u.text} for k, u in rows.items()],
            }
        ]
    }
    # Tight integer budget: only a few units fit per batch
    batches = automatic.plan_batches(
        list(rows),
        rows,
        canonical,
        0,
        "a" * 64,
        limits=400,
        output_tokens=100,
    )
    assert len(batches) > 1
    total_planned = sum(len(group) for _, group in batches)
    assert total_planned == 10


@pytest.mark.asyncio
async def test_automatic_review_document_uses_document_group_models():
    """review_document pins models from document_processing instead of chatbot default."""
    db = AsyncMock()
    db.add = MagicMock()
    db.scalar.return_value = None
    blob = AsyncMock()
    chat = AsyncMock()
    actor = AuthActor(
        actor_type="user",
        actor_id="user_1",
        username="test_user",
        system_role="admin",
        permissions=frozenset(),
        active_role="admin",
    )
    run = SimpleNamespace(
        id="ocr_run_1",
        workspace_id="ws_1",
        collection_id="col_1",
        source_id="src_1",
        revision_id="rev_1",
    )
    unit = SimpleNamespace(evidence_id="ev_01", text="Nội dung kiểm tra")
    doc = SimpleNamespace(version=0, canonical_sha256="hash_doc", units=[unit])

    mock_group = DocumentGroup(
        mode="priority",
        models=(GroupModel("doc_model_custom", 2),),
    )

    mock_runtime = MagicMock(spec=ChatRuntime)
    mock_runtime.provider_id = "doc_model_custom"
    mock_runtime.model_name = "custom-llm"
    mock_runtime.token_limits = ModelTokenLimits(context_window_tokens=32768, max_output_tokens=4096)
    mock_runtime.routing_trace = ()
    mock_runtime.inference_configuration_hash.return_value = "cfg_custom"

    mock_budget = RequestTokenBudget(
        input_tokens=100,
        reserve_tokens=4096,
        max_output_tokens=4096,
        total_reserved_tokens=4196,
    )

    with (
        patch("qnu.domains.ocr.review.service.authorize", return_value=None),
        patch("qnu.domains.ocr.review.service.load_review", return_value=(doc, {"pages": [{"page_number": 1, "blocks": [{"evidence_id": "ev_01", "type": "paragraph", "text": "abc", "bbox": {}}]}]})),
        patch("qnu.domains.ocr.review.automatic.resolve_revision_scope", return_value=SimpleNamespace(extension=".pdf")),
        patch("qnu.domains.ocr.review.service.document_metadata", return_value={"source_title": "Quy chế đào tạo"}),
        patch("qnu.domains.ocr.review.defaults.read", return_value=defaults.SpellingDefaults(ocr=True, pdf_text=True, word_text=True, total_passes=2)),
        patch("qnu.domains.ocr.review.automatic.resolve_document_group", return_value=mock_group),
        patch("qnu.domains.ocr.review.automatic.prepare_chat_limits", return_value=(mock_runtime, mock_budget)) as prep_mock,
        patch("qnu.domains.ocr.review.automatic._resume_results", return_value=[]),
        patch("qnu.domains.ocr.review.detection.check_running", return_value=SpellingRun(id="spl_new", canonical_sha256="hash_doc", trace={})),
        patch("qnu.domains.ocr.review.automatic._aggregate", return_value=None),
        patch("qnu.domains.ocr.review.automatic._review_batches", return_value=("completed", "spl_new")) as review_mock,
    ):
        status, check_id = await automatic.review_document(
            db,
            blob,
            chat,
            actor,
            run,
            version=0,
            automatic=True,
            pass_number=1,
            total_passes=2,
        )

    assert status == "completed"
    assert check_id == "spl_new"
    # Proves document_processing model was pinned instead of chat default
    prep_mock.assert_called_once()
    assert prep_mock.call_args.kwargs["provider_id"] == "doc_model_custom"
    assert review_mock.call_args.kwargs["document_metadata"] == {"source_title": "Quy chế đào tạo"}


@pytest.mark.asyncio
async def test_review_batches_parallel_work_stealing_and_provider_attribution():
    """_review_batches distributes batches across slots via work-stealing and tags provider_id."""
    db = AsyncMock()
    blob = AsyncMock()
    chat = AsyncMock()
    actor = AuthActor(
        actor_type="user",
        actor_id="user_1",
        username="test_user",
        system_role="admin",
        permissions=frozenset(),
        active_role="admin",
    )

    doc = SimpleNamespace(version=0, canonical_sha256="hash_valid", units=[])
    index = MagicMock()

    runtime_fast = MagicMock()
    runtime_fast.provider_id = "provider_fast"
    slot_fast = automatic.SpellingSlot(
        provider_id="provider_fast",
        concurrency=2,
        runtime=runtime_fast,
        budget=MagicMock(),
        configuration_hash="cfg_fast",
    )

    runtime_slow = MagicMock()
    runtime_slow.provider_id = "provider_slow"
    slot_slow = automatic.SpellingSlot(
        provider_id="provider_slow",
        concurrency=1,
        runtime=runtime_slow,
        budget=MagicMock(),
        configuration_hash="cfg_slow",
    )

    batches = [(0, ["ev_1"]), (1, ["ev_2"]), (2, ["ev_3"])]
    positions = {"ev_1": 0, "ev_2": 1, "ev_3": 2}

    parent = SpellingRun(
        id="parent_chk_1",
        canonical_sha256="hash_valid",
        status="running",
        pass_number=1,
        total_passes=2,
        checked_evidence_ids=[],
        suggestions=[],
        trace={},
    )

    now = datetime.now(UTC)

    async def fake_inspect(*args, **kwargs):
        group = kwargs.get("group") or args[10]
        runtime_arg = kwargs.get("runtime") or args[6]
        return DetectionResponse(
            id=f"det_{group[0]}",
            status="completed",
            version=0,
            canonical_sha256="hash_valid",
            checked_evidence_ids=group,
            suggestions=[
                Suggestion(
                    evidence_id=group[0],
                    start=0,
                    end=3,
                    original="abc",
                    replacement="ABC",
                    reason="Viết hoa",
                    provider_id=runtime_arg.provider_id,
                )
            ],
            withheld_suggestions=[],
            rejected_suggestions=[],
            error_code=None,
            usage_id=None,
            created_at=now,
        )

    with (
        patch("qnu.domains.ocr.review.detection.check_running", return_value=parent),
        patch("qnu.domains.ocr.review.automatic._inspect_batch", side_effect=fake_inspect),
        patch("qnu.domains.ocr.review.automatic._finish", return_value=("completed", "parent_chk_1")),
    ):
        status, check_id = await automatic._review_batches(
            db,
            blob,
            chat,
            actor,
            "run_1",
            doc,
            index,
            [slot_fast, slot_slow],
            "parent_chk_1",
            batches,
            [],
            positions,
            pass_number=1,
            total_passes=2,
        )

    assert status == "completed"
    assert check_id == "parent_chk_1"
    assert len(parent.suggestions) == 3
    # Every suggestion has provider_id tagged
    for s in parent.suggestions:
        assert s["provider_id"] in {"provider_fast", "provider_slow"}

    # batch_providers recorded in trace
    assert "batch_providers" in parent.trace
    assert len(parent.trace["batch_providers"]) == 3
    assert set(parent.trace["used_providers"]).issubset({"provider_fast", "provider_slow"})


@pytest.mark.asyncio
async def test_review_batches_stops_on_hash_mismatch_during_execution():
    """_review_batches stops immediately with hash_mismatch_stopped if text was modified."""
    db = AsyncMock()
    blob = AsyncMock()
    chat = AsyncMock()
    actor = AuthActor(
        actor_type="user",
        actor_id="user_1",
        username="test_user",
        system_role="admin",
        permissions=frozenset(),
        active_role="admin",
    )

    doc = SimpleNamespace(version=0, canonical_sha256="hash_new_modified", units=[])
    index = MagicMock()

    slot = automatic.SpellingSlot(
        provider_id="provider_1",
        concurrency=1,
        runtime=MagicMock(),
        budget=MagicMock(),
        configuration_hash="cfg_1",
    )

    batches = [(0, ["ev_1"])]
    positions = {"ev_1": 0}

    # parent in DB has old hash
    parent_old = SpellingRun(
        id="parent_chk_old",
        canonical_sha256="hash_old_stale",
        status="running",
        pass_number=1,
        total_passes=2,
        checked_evidence_ids=[],
        suggestions=[],
        trace={},
    )

    with (
        patch("qnu.domains.ocr.review.detection.check_running", return_value=parent_old),
        patch("qnu.domains.ocr.review.automatic._finish", return_value=("hash_mismatch_stopped", "parent_chk_old")),
    ):
        status, _check_id = await automatic._review_batches(
            db,
            blob,
            chat,
            actor,
            "run_1",
            doc,
            index,
            [slot],
            "parent_chk_old",
            batches,
            [],
            positions,
        )

    assert status == "hash_mismatch_stopped"


@pytest.mark.asyncio
async def test_settings_spelling_endpoint_read_and_save():
    """Test get_defaults and update_defaults handlers directly."""
    from qnu.domains.ocr.review import defaults_router

    db = AsyncMock()
    # Mock defaults.read
    with patch(
        "qnu.domains.ocr.review.defaults_router.read",
        return_value=defaults.SpellingDefaults(ocr=True, pdf_text=False, word_text=True, total_passes=3),
    ):
        res = await defaults_router.get_defaults(db)
        assert res.total_passes == 3
        assert res.word_text is True

    # Mock defaults.save
    req = defaults.SpellingDefaults(ocr=False, pdf_text=True, word_text=False, total_passes=4)
    with patch("qnu.domains.ocr.review.defaults_router.save", return_value=req):
        saved = await defaults_router.update_defaults(req, db)
        assert saved.total_passes == 4
        assert saved.pdf_text is True


@pytest.mark.asyncio
async def test_rerun_checks_force_queues_fresh_job_even_when_completed():
    """force=True bypasses terminal completed cache and enqueues a new forced spelling job."""
    from qnu.domains.ocr.review import router
    from qnu.domains.ocr.review.schemas import RerunReviewRequest

    db = AsyncMock()
    run = SimpleNamespace(
        id="ocr_1",
        workspace_id="ws_1",
        collection_id="col_1",
        source_id="src_1",
        revision_id="rev_1",
    )
    actor = AuthActor(
        actor_type="user",
        actor_id="user_1",
        username="test_user",
        system_role="admin",
        permissions=frozenset(),
        active_role="admin",
    )
    existing_completed = SimpleNamespace(
        id="spl_old",
        status="completed",
        scope="full",
    )
    job_queue = AsyncMock()

    with (
        patch("qnu.domains.ocr.review.service.authorize", return_value=None),
        patch("qnu.domains.ocr.review.service.version_row", return_value=None),
        patch("qnu.domains.ocr.review.detection.list_checks", return_value=[existing_completed]),
    ):
        non_forced = await router.rerun_checks(
            RerunReviewRequest(version=0, retry=True, force=False),
            run=run,
            db=db,
            actor=actor,
            job_queue=job_queue,
        )
        assert non_forced.status == "completed"
        job_queue.enqueue.assert_not_called()

        forced = await router.rerun_checks(
            RerunReviewRequest(version=0, retry=False, force=True),
            run=run,
            db=db,
            actor=actor,
            job_queue=job_queue,
        )
        assert forced.status == "queued"
        job_queue.enqueue.assert_awaited_once()
        call = job_queue.enqueue.call_args
        assert call.args[0] == "spelling_check_job"
        assert call.args[1] == "ocr_1"
        assert call.args[2] == 0
        assert call.args[-1] is True
        assert ":force:" in call.kwargs["job_id"]


@pytest.mark.asyncio
async def test_multi_pass_aggregate_drops_overlapping_suggestions():
    """Pass 2 aggregate drops Pass 2 suggestions and withheld items that overlap Pass 1 spans."""
    db = AsyncMock()
    parent_pass1 = SpellingRun(
        id="pass1_overlap",
        canonical_sha256="hash_ov",
        suggestions=[
            {
                "evidence_id": "ev_p001_b008",
                "start": 60,
                "end": 63,
                "original": "bồi",
                "replacement": "bởi",
                "reason": "Sai chính tả",
                "pass_number": 1,
            }
        ],
    )
    db.get.return_value = parent_pass1
    current_pass2 = SpellingRun(
        id="pass2_overlap",
        pass_number=2,
        parent_run_id="pass1_overlap",
        canonical_sha256="hash_ov",
        checked_evidence_ids=[],
        suggestions=[],
        trace={},
    )
    now = datetime.now(UTC)
    raw_results = [
        DetectionResponse(
            id="det_ov",
            status="completed",
            version=0,
            canonical_sha256="hash_ov",
            checked_evidence_ids=["ev_p001_b008"],
            suggestions=[
                Suggestion(
                    evidence_id="ev_p001_b008",
                    start=60,
                    end=68,
                    original="bồi Luật",
                    replacement="bởi Luật",
                    reason="Ngữ cảnh",
                ),
                Suggestion(
                    evidence_id="ev_p001_b008",
                    start=75,
                    end=80,
                    original="giang",
                    replacement="giảng",
                    reason="Dấu thanh",
                ),
            ],
            withheld_suggestions=[
                Suggestion(
                    evidence_id="ev_p001_b008",
                    start=60,
                    end=63,
                    original="bồi",
                    replacement="bởi",
                    reason="Cần dò",
                    review_reason="source_image_required",
                ),
            ],
            rejected_suggestions=[],
            error_code=None,
            usage_id=None,
            created_at=now,
        )
    ]

    with patch("qnu.domains.ocr.review.detection.ignored_suggestions", return_value={}):
        await automatic._aggregate(db, current_pass2, raw_results, {"ev_p001_b008": 0})

    spans = [(s["start"], s["end"]) for s in current_pass2.suggestions]
    assert spans == [(60, 63), (75, 80)]
    assert current_pass2.trace["withheld_suggestions"] == []
    overlap_rejects = [
        r for r in current_pass2.trace["rejected_suggestions"] if r["reason"] == "overlap"
    ]
    assert len(overlap_rejects) == 2


@pytest.mark.asyncio
async def test_legacy_stored_overlap_filtered_on_read_and_approval():
    """Already-stored overlapping suggestions in DB are pruned symmetrically on read and approval."""
    from qnu.domains.ocr.review import service
    from qnu.domains.ocr.review.schemas import SpellingEdit, TextChange

    now = datetime.now(UTC)
    legacy_run = SpellingRun(
        id="spl_legacy",
        run_id="ocr_legacy",
        workspace_id="ws_1",
        collection_id="col_1",
        created_by="user_1",
        idempotency_key="k",
        request_hash="h",
        status="completed",
        version=0,
        canonical_sha256="hash_leg",
        pass_number=2,
        total_passes=2,
        pass_name="context_terminology",
        parent_run_id="spl_p1",
        checked_evidence_ids=["ev_p001_b008"],
        suggestions=[
            {
                "evidence_id": "ev_p001_b008",
                "start": 60,
                "end": 63,
                "original": "bồi",
                "replacement": "bởi",
                "reason": "Sai chính tả",
                "pass_number": 1,
            },
            {
                "evidence_id": "ev_p001_b008",
                "start": 60,
                "end": 68,
                "original": "bồi Luật",
                "replacement": "bởi Luật",
                "reason": "Ngữ cảnh",
                "pass_number": 2,
            },
        ],
        trace={"withheld_suggestions": [], "rejected_suggestions": []},
        created_at=now,
        expires_at=now,
    )

    resp = detection.detection_response(legacy_run, ignored=[])
    assert [(s.start, s.end) for s in resp.suggestions] == [(60, 63)]

    db = AsyncMock()
    scalars_res = MagicMock()
    scalars_res.all.return_value = []
    db.scalars.return_value = scalars_res

    before_text = "x" * 60 + "bồi Luật giáo dục"
    after_text = "x" * 60 + "bởi Luật giáo dục"
    await service.require_all_handled(
        db,
        legacy_run,
        [
            TextChange(
                evidence_id="ev_p001_b008",
                before=before_text,
                after=after_text,
                spelling_edits=[SpellingEdit(start=60, end=63, replacement="bởi")],
            )
        ],
    )


@pytest.mark.asyncio
async def test_status_summary_clears_pending_count_when_reviewed():
    """Once a spelling check is approved, status_summary reports pending_count=0."""
    db = AsyncMock()
    exec_result = MagicMock()
    now = datetime.now(UTC)
    exec_result.one_or_none.return_value = SimpleNamespace(
        status="completed",
        running=False,
        reviewed_at=now,
        checked_evidence_ids=["ev_1", "ev_2"],
        total_evidence_count=2,
        scope="full",
        ignored_count=1,
        suggestions=99,
        pass_number=2,
        total_passes=2,
        pass_name="context_terminology",
    )
    db.execute.return_value = exec_result

    run = SimpleNamespace(
        id="ocr_1",
        workspace_id="ws_1",
        collection_id="col_1",
        status="completed",
        finished_at=now,
    )
    summary = await detection.status_summary(db, run, version=1)
    assert summary.check is not None
    assert summary.check.reviewed_at == now
    assert summary.check.pending_count == 0
    assert summary.check.ignored_count == 1


@pytest.mark.asyncio
async def test_legacy_clamped_span_end_normalized_on_read_and_approval():
    """Legacy stored spans with end > len(text) are clamped to start + len(original) cleanly."""
    from qnu.domains.ocr.review import service
    from qnu.domains.ocr.review.schemas import SpellingEdit, TextChange

    now = datetime.now(UTC)
    legacy_run = SpellingRun(
        id="spl_clamped",
        run_id="ocr_clamped",
        workspace_id="ws_1",
        collection_id="col_1",
        created_by="user_1",
        idempotency_key="k",
        request_hash="h",
        status="completed",
        version=0,
        canonical_sha256="hash_clamp",
        pass_number=2,
        total_passes=2,
        pass_name="context_terminology",
        parent_run_id="spl_p1",
        checked_evidence_ids=["ev_p001_b006"],
        suggestions=[
            {
                "evidence_id": "ev_p001_b006",
                "start": 0,
                "end": 11,
                "original": "QUYÊT ĐỊNH",
                "replacement": "QUYẾT ĐỊNH",
                "reason": "Lỗi dấu",
                "pass_number": 1,
            }
        ],
        trace={"withheld_suggestions": [], "rejected_suggestions": []},
        created_at=now,
        expires_at=now,
    )

    resp = detection.detection_response(legacy_run, ignored=[])
    assert [(s.start, s.end) for s in resp.suggestions] == [(0, 10)]

    db = AsyncMock()
    scalars_res = MagicMock()
    scalars_res.all.return_value = []
    db.scalars.return_value = scalars_res

    await service.require_all_handled(
        db,
        legacy_run,
        [
            TextChange(
                evidence_id="ev_p001_b006",
                before="QUYÊT ĐỊNH",
                after="QUYẾT ĐỊNH",
                spelling_edits=[SpellingEdit(start=0, end=10, replacement="QUYẾT ĐỊNH")],
            )
        ],
    )


@pytest.mark.asyncio
async def test_explicit_edit_can_supersede_prior_ignored_disposition():
    """Applying or hand-editing a previously ignored suggestion validates cleanly and reports superseded spans."""
    from qnu.domains.ocr.review import service
    from qnu.domains.ocr.review.schemas import SpellingEdit, TextChange

    now = datetime.now(UTC)
    run = SpellingRun(
        id="spl_sup",
        run_id="ocr_sup",
        workspace_id="ws_1",
        collection_id="col_1",
        created_by="user_1",
        idempotency_key="k",
        request_hash="h",
        status="completed",
        version=0,
        canonical_sha256="hash_sup",
        pass_number=2,
        total_passes=2,
        pass_name="context_terminology",
        parent_run_id="spl_p1",
        checked_evidence_ids=["ev_1"],
        suggestions=[
            {
                "evidence_id": "ev_1",
                "start": 0,
                "end": 10,
                "original": "biên bản h",
                "replacement": "biên bản họp",
                "reason": "Lỗi chính tả",
                "pass_number": 1,
            }
        ],
        trace={"withheld_suggestions": [], "rejected_suggestions": []},
        created_at=now,
        expires_at=now,
    )

    db = AsyncMock()
    scalars_res = MagicMock()
    scalars_res.all.return_value = [
        SpellingDisposition(
            id="ign_1",
            check_id="spl_sup",
            evidence_id="ev_1",
            span_start=0,
            span_end=10,
        )
    ]
    db.scalars.return_value = scalars_res

    superseded = await service.require_all_handled(
        db,
        run,
        [
            TextChange(
                evidence_id="ev_1",
                before="biên bản h",
                after="biên bản họ",
                spelling_edits=[SpellingEdit(start=0, end=10, replacement="biên bản họ")],
            )
        ],
    )
    assert superseded == {("ev_1", 0, 10)}


def test_spelling_defaults_normalizes_domain_glossary():
    policy = defaults.SpellingDefaults(
        domain_glossary=["  ĐHQN ", "qnu", "ĐHQN", "Trường  Đại học   Quy Nhơn", "", "   "]
    )
    assert policy.domain_glossary == ["ĐHQN", "qnu", "Trường Đại học Quy Nhơn"]


@pytest.mark.asyncio
async def test_spelling_check_job_forwards_retry_when_chaining_to_pass_2():
    from qnu.workers.tasks import ocr

    container = MagicMock()
    container.blob_store = AsyncMock()
    container.chat_model = MagicMock()
    container.ocr_engine = None
    container.job_queue = MagicMock()
    container.job_queue.enqueue = AsyncMock()

    db = AsyncMock()
    db.get = AsyncMock(
        return_value=SimpleNamespace(
            id="ocr_run_retry",
            status="completed",
            requested_by="user_1",
        )
    )
    context = {"container": container}
    with (
        patch("qnu.workers.tasks.ocr.AsyncSessionFactory") as session_maker,
        patch("qnu.workers.tasks.ocr.defaults.read", AsyncMock(return_value=SimpleNamespace(total_passes=2))),
        patch("qnu.workers.tasks.ocr.review_document", AsyncMock(return_value=("completed", "spl_p1"))),
    ):
        session_maker.return_value.__aenter__.return_value = db
        status = await ocr.spelling_check_job(
            context,
            "ocr_run_retry",
            0,
            True,
            True,
            1,
        )

    assert status == "completed"
    container.job_queue.enqueue.assert_awaited_once()
    call = container.job_queue.enqueue.call_args
    assert call.args[0] == "spelling_check_job"
    assert call.args[3] is True  # retry forwarded
    assert ":p2:retry:" in call.kwargs["job_id"]


@pytest.mark.asyncio
async def test_list_checks_orders_newest_created_at_before_older_higher_pass():
    from qnu.domains.ocr.review import detection

    executed_queries = []
    db = AsyncMock()

    async def _scalars(query):
        executed_queries.append(str(query))
        result = MagicMock()
        result.all.return_value = []
        return result

    db.scalars = _scalars
    run = SimpleNamespace(id="ocr_order", workspace_id="ws_1", collection_id="col_1")
    with (
        patch("qnu.domains.ocr.review.detection.ignored_suggestions", AsyncMock(return_value={})),
        patch("qnu.domains.ocr.review.detection.reviews_for", AsyncMock(return_value={})),
    ):
        await detection.list_checks(db, run, 0)

    sql = executed_queries[0]
    created_pos = sql.index("ocr_spelling_runs.created_at DESC")
    pass_pos = sql.index("ocr_spelling_runs.pass_number DESC")
    assert created_pos < pass_pos


@pytest.mark.asyncio
async def test_spelling_check_job_chains_pass_2_for_manual_full_review():
    from qnu.workers.tasks import ocr

    container = MagicMock()
    container.blob_store = AsyncMock()
    container.chat_model = MagicMock()
    container.ocr_engine = None
    container.job_queue = MagicMock()
    container.job_queue.enqueue = AsyncMock()

    db = AsyncMock()
    db.get = AsyncMock(
        return_value=SimpleNamespace(
            id="ocr_manual_full",
            status="completed",
            requested_by="user_1",
        )
    )
    context = {"container": container}
    with (
        patch("qnu.workers.tasks.ocr.AsyncSessionFactory") as session_maker,
        patch("qnu.workers.tasks.ocr.defaults.read", AsyncMock(return_value=SimpleNamespace(total_passes=2))),
        patch("qnu.workers.tasks.ocr.review_document", AsyncMock(return_value=("completed", "spl_p1_full"))),
    ):
        session_maker.return_value.__aenter__.return_value = db
        status = await ocr.spelling_check_job(
            context,
            "ocr_manual_full",
            0,
            False,
            False,
            1,
        )

    assert status == "completed"
    container.job_queue.enqueue.assert_awaited_once()
    call = container.job_queue.enqueue.call_args
    assert call.args[0] == "spelling_check_job"
    assert call.args[4] is False  # automatic stays False for manual full review
    assert call.args[5] == 2  # pass_number = 2
    assert call.kwargs["job_id"] == "qnu:v1:spelling:ocr_manual_full:0:p2:full:spl_p1_full"


@pytest.mark.asyncio
async def test_rerun_checks_upgrades_selected_scope_with_manual_full_job():
    from qnu.domains.ocr.review import router
    from qnu.domains.ocr.review.schemas import RerunReviewRequest

    run = SimpleNamespace(id="ocr_sel", workspace_id="ws_1", collection_id="col_1")
    selected_check = SimpleNamespace(id="spl_sel_1", scope="selected", status="completed")
    job_queue = MagicMock()
    job_queue.enqueue = AsyncMock()

    with (
        patch("qnu.domains.ocr.review.router.service.authorize", AsyncMock()),
        patch("qnu.domains.ocr.review.router.service.version_row", AsyncMock()),
        patch("qnu.domains.ocr.review.router.detection.list_checks", AsyncMock(return_value=[selected_check])),
    ):
        res = await router.rerun_checks(
            body=RerunReviewRequest(version=0, retry=False, force=False),
            run=run,
            db=AsyncMock(),
            actor=MagicMock(),
            job_queue=job_queue,
        )

    assert res.status == "queued"
    job_queue.enqueue.assert_awaited_once_with(
        "spelling_check_job",
        "ocr_sel",
        0,
        False,
        job_id="qnu:v1:spelling:ocr_sel:0:full:spl_sel_1",
    )

    job_queue.enqueue.reset_mock()
    with (
        patch("qnu.domains.ocr.review.router.service.authorize", AsyncMock()),
        patch("qnu.domains.ocr.review.router.service.version_row", AsyncMock()),
        patch("qnu.domains.ocr.review.router.detection.list_checks", AsyncMock(return_value=[selected_check])),
    ):
        res_force = await router.rerun_checks(
            body=RerunReviewRequest(version=0, retry=False, force=True),
            run=run,
            db=AsyncMock(),
            actor=MagicMock(),
            job_queue=job_queue,
        )

    assert res_force.status == "queued"
    call = job_queue.enqueue.call_args
    assert call.args == ("spelling_check_job", "ocr_sel", 0, False, False, 1, None, None, True)
    assert call.kwargs["job_id"].startswith("qnu:v1:spelling:ocr_sel:0:force:")


def test_spelling_edit_allows_deleting_ocr_garbage_block():
    from qnu.domains.ocr.artifacts.canonical import render_markdown
    from qnu.domains.ocr.review import service, text
    from qnu.domains.ocr.review.schemas import SpellingEdit, Suggestion, TextChange
    from qnu.platform.errors import Conflict

    doc = {
        "identity": {"source_sha256": "abc", "run_id": "ocr_1", "generation": 1},
        "processing": {},
        "pages": [
            {
                "page_number": 15,
                "status": "completed",
                "blocks": [
                    {
                        "evidence_id": "ev_p015_b010",
                        "type": "paragraph",
                        "text": "虎",
                        "bbox": {},
                    }
                ],
            }
        ],
    }
    suggestion = Suggestion(
        evidence_id="ev_p015_b010",
        start=0,
        end=1,
        original="虎",
        replacement="đ",
        reason="Lỗi OCR từ nét chữ ký nháy",
    )
    delete_change = TextChange(
        evidence_id="ev_p015_b010",
        before="虎",
        after="",
        spelling_edits=[SpellingEdit(start=0, end=1, replacement="")],
    )
    resolved = service._replay_spelling_edits(
        delete_change,
        delete_change.spelling_edits,
        {(0, 1): suggestion},
    )
    assert resolved == {(0, 1)}

    # Whitespace-only replacement is still rejected
    whitespace_change = TextChange(
        evidence_id="ev_p015_b010",
        before="虎",
        after="  ",
        spelling_edits=[SpellingEdit(start=0, end=1, replacement="  ")],
    )
    assert (
        service._replay_spelling_edits(
            whitespace_change,
            whitespace_change.spelling_edits,
            {(0, 1): suggestion},
        )
        is None
    )

    revised = text.apply_changes(doc, [delete_change])
    assert revised["pages"][0]["blocks"][0]["text"] == ""
    md = render_markdown(revised)
    assert "虎" not in md

    # Free-form edit without spelling_edits still blocks blanking out a paragraph
    free_blank = TextChange(evidence_id="ev_p015_b010", before="虎", after="")
    with pytest.raises(Conflict) as exc_info:
        text.apply_changes(doc, [free_blank])
    assert exc_info.value.code == "ocr_text_empty"


def test_allow_delete_clears_garbage_block_and_source_copy_skips_it():
    from qnu.domains.knowledge.compilation.source_first import build_source_draft
    from qnu.domains.ocr.review import text
    from qnu.domains.ocr.review.schemas import TextChange
    from qnu.platform.errors import Conflict

    bbox = {"x0": 0.1, "y0": 0.1, "x1": 0.5, "y1": 0.2, "units": "normalized_0_1"}
    doc = {
        "identity": {
            "run_id": "ocr_685",
            "generation": 1,
            "source_id": "src_685",
            "revision_id": "rev_685",
            "revision_no": 1,
            "source_sha256": "a" * 64,
            "file_name": "685.pdf",
        },
        "evidence": {
            "p1_b1": {"page": 1, "kind": "paragraph", "bbox": bbox},
            "p1_b2": {"page": 1, "kind": "paragraph", "bbox": bbox},
        },
        "pages": [
            {
                "page_number": 1,
                "status": "ok",
                "blocks": [
                    {
                        "evidence_id": "p1_b1",
                        "type": "paragraph",
                        "text": "ĐẾN Số: 685 Ngày: 08/4/2026",
                        "bbox": bbox,
                        "requires_review": True,
                    },
                    {
                        "evidence_id": "p1_b2",
                        "type": "paragraph",
                        "text": "Quy định về kiểm định chất lượng cơ sở giáo dục đại học.",
                        "bbox": bbox,
                    },
                ],
            }
        ],
    }

    # Explicit allow_delete removes stamp garbage and clears requires_review
    revised = text.apply_changes(
        doc,
        [
            TextChange(
                evidence_id="p1_b1",
                before="ĐẾN Số: 685 Ngày: 08/4/2026",
                after="",
                allow_delete=True,
            )
        ],
    )
    assert doc["pages"][0]["blocks"][0]["text"] == "ĐẾN Số: 685 Ngày: 08/4/2026"
    assert revised["pages"][0]["blocks"][0]["text"] == ""
    assert revised["pages"][0]["blocks"][0]["requires_review"] is False

    # Whitespace-only even with allow_delete=True is still rejected
    with pytest.raises(Conflict) as exc_info:
        text.apply_changes(
            doc,
            [
                TextChange(
                    evidence_id="p1_b1",
                    before="ĐẾN Số: 685 Ngày: 08/4/2026",
                    after="   ",
                    allow_delete=True,
                )
            ],
        )
    assert exc_info.value.code == "ocr_text_empty"

    # Packaging into source_copy draft cleanly skips the deleted stamp with no bogus warning
    wrapped = [
        {
            "ocr_run_id": "ocr_685",
            "canonical_sha256": "b" * 64,
            "manifest_sha256": "c" * 64,
            "identity": revised["identity"],
            "evidence": revised["evidence"],
            "pages": revised["pages"],
        }
    ]
    draft = build_source_draft("685", wrapped, "cmp_test_1")
    all_texts = [p["text"] for s in draft["sections"] for p in s["paragraphs"]]
    assert all("ĐẾN Số: 685" not in t for t in all_texts)
    assert any("Quy định về kiểm định" in t for t in all_texts)
    assert not any(s["heading"] == "Giới hạn dữ liệu trích xuất" for s in draft["sections"])


def test_foreign_cjk_detector_flags_stray_ocr_glitches_and_skips_chinese_docs():
    from qnu.domains.ocr.review.preflight import (
        build_foreign_cjk_withheld_suggestions,
        build_preflight_hints,
        find_foreign_cjk_spans,
    )
    from qnu.domains.ocr.review.schemas import TextUnit

    vi_units = [
        TextUnit(
            evidence_id="ev_1",
            page=1,
            kind="text",
            text="Hướng dẫn nhập học trực tuyến Trường Đại học Quy Nhơn năm 2026 dành cho tân sinh viên.",
            original_text="Hướng dẫn nhập học trực tuyến Trường Đại học Quy Nhơn năm 2026 dành cho tân sinh viên.",
            bbox={},
        ),
        TextUnit(
            evidence_id="ev_2",
            page=2,
            kind="text",
            text="Bước 2: Chọn hình thức thanh toán 三 trên giao diện cổng thanh toán trực tuyến.",
            original_text="Bước 2: Chọn hình thức thanh toán 三 trên giao diện cổng thanh toán trực tuyến.",
            bbox={},
        ),
        TextUnit(
            evidence_id="ev_3",
            page=3,
            kind="text",
            text="汉语水平考试 (Chứng chỉ năng lực Hán ngữ quốc tế)",
            original_text="汉语水平考试 (Chứng chỉ năng lực Hán ngữ quốc tế)",
            bbox={},
        ),
    ]

    # Stray '三' in ev_2 is detected; legitimate >=4-char Chinese heading in ev_3 is NOT flagged.
    spans = find_foreign_cjk_spans(vi_units)
    assert list(spans.keys()) == ["ev_2"]
    assert spans["ev_2"][0][2] == "三"

    # build_preflight_hints surfaces the stray CJK hint for the spelling LLM.
    hints = build_preflight_hints(vi_units)
    assert any(h["suspect"] == "三" for h in hints.get("ev_2", []))

    # Uncovered stray CJK is escalated to Cần dò (source_image_required) so Vision verifies it.
    withheld = build_foreign_cjk_withheld_suggestions(vi_units, [], [], pass_number=2)
    assert len(withheld) == 1
    assert withheld[0]["evidence_id"] == "ev_2"
    assert withheld[0]["original"] == "三"
    assert withheld[0]["review_reason"] == "source_image_required"
    assert withheld[0]["pass_number"] == 2

    # If LLM already proposed a fix overlapping that span, do NOT duplicate into Cần dò.
    start, end, _ = spans["ev_2"][0]
    already_covered = [{"evidence_id": "ev_2", "start": start, "end": end}]
    assert build_foreign_cjk_withheld_suggestions(vi_units, already_covered, []) == []
    assert build_foreign_cjk_withheld_suggestions(
        vi_units, [], [], ignored_spans={("ev_2", start, end)}
    ) == []

    # A genuine Chinese-language document (high CJK ratio) must NOT trigger false positives.
    zh_units = [
        TextUnit(
            evidence_id="zh_1",
            page=1,
            kind="text",
            text="规仁大学汉语国际教育专业招生简章 2026年课程设置与学费说明。",
            original_text="规仁大学汉语国际教育专业招生简章 2026年课程设置与学费说明。",
            bbox={},
        ),
        TextUnit(
            evidence_id="zh_2",
            page=1,
            kind="text",
            text="Trường Đại học Quy Nhơn - Khoa Ngoại ngữ.",
            original_text="Trường Đại học Quy Nhơn - Khoa Ngoại ngữ.",
            bbox={},
        ),
    ]
    assert find_foreign_cjk_spans(zh_units) == {}
    assert build_foreign_cjk_withheld_suggestions(zh_units, [], []) == []


def test_foreign_cjk_detector_catches_isolated_hallucinated_chinese_sentence_in_vietnamese_doc():
    from qnu.domains.ocr.review.preflight import (
        build_foreign_cjk_withheld_suggestions,
        find_foreign_cjk_spans,
    )
    from qnu.domains.ocr.review.schemas import TextUnit

    vi_filler = (
        "Trường Đại học Quy Nhơn ban hành quy chế đào tạo đại học chính quy theo hệ thống tín chỉ "
        "áp dụng cho toàn bộ sinh viên các khóa tuyển sinh đại học và sau đại học tại cơ sở chính. "
    ) * 8
    units = [
        TextUnit(
            evidence_id="ev_vi_1",
            page=1,
            kind="text",
            text=vi_filler,
            original_text=vi_filler,
            bbox={},
        ),
        TextUnit(
            evidence_id="ev_cjk_hallucination",
            page=11,
            kind="text",
            text="2. 本次发行的募集资金总额为人民币1,000万元，扣除发行费用后，公司以自有资金进行现金管理。",
            original_text="2. 本次发行的募集资金总额为人民币1,000万元，扣除发行费用后，公司以自有资金进行现金管理。",
            bbox={},
        ),
        TextUnit(
            evidence_id="ev_bilingual",
            page=12,
            kind="text",
            text="汉语水平考试 (Chứng chỉ năng lực Hán ngữ quốc tế)",
            original_text="汉语水平考试 (Chứng chỉ năng lực Hán ngữ quốc tế)",
            bbox={},
        ),
        TextUnit(
            evidence_id="ev_lone_mu",
            page=68,
            kind="text",
            text="μ",
            original_text="μ",
            bbox={},
        ),
        TextUnit(
            evidence_id="ev_formula_mu",
            page=69,
            kind="text",
            text="Kích thước mẫu đo là 10 μm theo tiêu chuẩn.",
            original_text="Kích thước mẫu đo là 10 μm theo tiêu chuẩn.",
            bbox={},
        ),
    ]
    spans = find_foreign_cjk_spans(units)
    assert list(spans.keys()) == ["ev_cjk_hallucination", "ev_lone_mu"]
    assert spans["ev_cjk_hallucination"][0][2].startswith("2. 本次发行的募集资金")
    assert spans["ev_lone_mu"][0][2] == "μ"
    withheld = build_foreign_cjk_withheld_suggestions(units, [], [], pass_number=1)
    assert len(withheld) == 2
    assert {w["evidence_id"] for w in withheld} == {"ev_cjk_hallucination", "ev_lone_mu"}
    assert all(w["review_reason"] == "source_image_required" for w in withheld)



