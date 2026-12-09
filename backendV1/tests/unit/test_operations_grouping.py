from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

from qnu.domains.operations.jobs.catalog import _build_detail_summary
from qnu.domains.operations.schemas import JobView
from qnu.domains.operations.service import _group_jobs_by_target, _merge_spelling_passes


def _make_job(
    *,
    kind: str,
    job_id: str,
    created_at: datetime,
    status: str = "completed",
    source_id: str | None = "src_1",
    collection_id: str | None = "col_1",
    target_name: str | None = "Quy chế tuyển sinh đại học 2026 - 363",
    collection_name: str | None = "Tuyển sinh",
    error_code: str | None = None,
    detail_summary: str | None = None,
    group_key: str | None = None,
    spelling_group_id: str | None = None,
    pass_number: int | None = None,
    total_passes: int | None = None,
    suggestions_count: int | None = None,
    usage_tokens: int | None = None,
) -> JobView:
    return JobView(
        kind=kind,  # type: ignore[arg-type]
        id=job_id,
        workspace_id="ws_1",
        collection_id=collection_id,
        source_id=source_id,
        status=status,
        created_at=created_at,
        error_code=error_code,
        recovery_allowed=False,
        recovery_reason="done",
        target_name=target_name,
        collection_name=collection_name,
        detail_summary=detail_summary,
        group_key=group_key or (f"source:{source_id}" if source_id else f"collection:{collection_id}"),
        spelling_group_id=spelling_group_id,
        pass_number=pass_number,
        total_passes=total_passes,
        suggestions_count=suggestions_count,
        usage_tokens=usage_tokens,
    )


def test_merge_spelling_passes_combines_two_passes_into_single_step() -> None:
    t0 = datetime(2026, 12, 3, 18, 26, 22, tzinfo=UTC)
    pass1 = _make_job(
        kind="spelling",
        job_id="spl_1",
        created_at=t0,
        target_name="Quy chế tuyển sinh đại học 2026 - 363 (Vòng 1/2)",
        detail_summary="Bản v0 · Tự động · 8 gợi ý",
        spelling_group_id="grp_1",
        pass_number=1,
        total_passes=2,
        suggestions_count=8,
        usage_tokens=1200,
    )
    pass2 = _make_job(
        kind="spelling",
        job_id="spl_2",
        created_at=t0 + timedelta(seconds=42),
        target_name="Quy chế tuyển sinh đại học 2026 - 363 (Vòng 2/2)",
        detail_summary="Bản v0 · Tự động · 5 gợi ý",
        spelling_group_id="grp_1",
        pass_number=2,
        total_passes=2,
        suggestions_count=5,
        usage_tokens=900,
    )
    compiler = _make_job(
        kind="compiler",
        job_id="cmp_1",
        created_at=t0 + timedelta(minutes=2),
        detail_summary="Đợt #1 · Chuẩn hóa nguồn",
    )

    merged = _merge_spelling_passes([compiler, pass2, pass1])

    assert len(merged) == 2
    assert merged[0].id == "cmp_1"
    spelling = merged[1]
    assert spelling.kind == "spelling"
    assert spelling.target_name == "Quy chế tuyển sinh đại học 2026 - 363"
    assert spelling.detail_summary == "Bản v0 · 2/2 vòng · Tự động · 13 gợi ý"
    assert spelling.suggestions_count == 13
    assert spelling.usage_tokens == 2100
    assert spelling.passes is not None
    assert [p.id for p in spelling.passes] == ["spl_1", "spl_2"]


def test_group_jobs_by_target_merges_document_steps_and_separates_collections() -> None:
    t0 = datetime(2026, 12, 3, 18, 26, 0, tzinfo=UTC)
    doc_compiler = _make_job(
        kind="compiler",
        job_id="cmp_2",
        created_at=t0 + timedelta(minutes=5),
        source_id="src_363",
        detail_summary="Đợt #2 · Chuẩn hóa nguồn",
    )
    doc_spelling_p1 = _make_job(
        kind="spelling",
        job_id="spl_1",
        created_at=t0,
        source_id="src_363",
        target_name="Quy chế tuyển sinh đại học 2026 - 363 (Vòng 1/2)",
        detail_summary="Bản v0 · Tự động · 0 gợi ý",
        spelling_group_id="grp_1",
        pass_number=1,
        total_passes=2,
        suggestions_count=0,
    )
    doc_spelling_p2 = _make_job(
        kind="spelling",
        job_id="spl_2",
        created_at=t0 + timedelta(seconds=30),
        source_id="src_363",
        target_name="Quy chế tuyển sinh đại học 2026 - 363 (Vòng 2/2)",
        detail_summary="Bản v0 · Tự động · 0 gợi ý",
        spelling_group_id="grp_1",
        pass_number=2,
        total_passes=2,
        suggestions_count=0,
    )
    col_index_superseded = _make_job(
        kind="index",
        job_id="idx_1",
        created_at=t0 + timedelta(minutes=1),
        source_id=None,
        target_name="Tuyển sinh",
        status="cancelled",
        error_code="index_publication_changed",
        group_key="collection:col_1",
    )
    col_index_ok = _make_job(
        kind="index",
        job_id="idx_2",
        created_at=t0 + timedelta(minutes=6),
        source_id=None,
        target_name="Tuyển sinh",
        status="completed",
        group_key="collection:col_1",
    )

    merged = _merge_spelling_passes(
        [col_index_ok, doc_compiler, col_index_superseded, doc_spelling_p2, doc_spelling_p1]
    )
    groups = _group_jobs_by_target(merged)

    assert len(groups) == 2
    assert groups[0].group_key == "collection:col_1"
    assert groups[0].group_kind == "collection"
    assert groups[0].status == "completed"
    assert groups[0].step_count == 2
    assert groups[0].failed_count == 0

    assert groups[1].group_key == "source:src_363"
    assert groups[1].group_kind == "source"
    assert groups[1].title == "Quy chế tuyển sinh đại học 2026 - 363"
    assert groups[1].step_count == 2
    assert groups[1].raw_job_count == 3


def test_build_detail_summary_for_core_job_kinds() -> None:
    ocr_row = SimpleNamespace(revision_no=2, generation=1, config={"engine": "mineru"}, status="completed")
    assert _build_detail_summary("ocr", ocr_row) == ("Bản v2 · MinerU", None)

    spelling_row = SimpleNamespace(
        version=1,
        status="completed",
        suggestions=[{"id": "s1"}, {"id": "s2"}],
        trace={"automatic_document": True},
    )
    assert _build_detail_summary("spelling", spelling_row) == ("Bản v1 · Tự động · 2 gợi ý", 2)

    compiler_row = SimpleNamespace(
        generation=3,
        origin="model",
        config={"source_first": True},
        status="completed",
    )
    assert _build_detail_summary("compiler", compiler_row) == ("Đợt #3 · Chuẩn hóa nguồn", None)

    compiler_edit = SimpleNamespace(
        generation=4,
        origin="user_edit",
        config={},
        status="completed",
    )
    assert _build_detail_summary("compiler", compiler_edit) == ("Đợt #4 · Bản sửa thủ công", None)
