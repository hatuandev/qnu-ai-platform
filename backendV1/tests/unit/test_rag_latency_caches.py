"""Unit tests verifying lossless RAG latency caches and bounded neighbor queries."""

from types import SimpleNamespace

from qnu.domains.knowledge.index.artifact_cache import (
    clear_all_artifact_caches,
    get_manifest_chunks_map,
)
from qnu.domains.rag.answer.clause_context import clause_groups
from qnu.domains.rag.answer.source_text import passages
from qnu.domains.rag.answer.structure_context import _cached_records


def test_manifest_chunks_map_cache_returns_identical_mapping():
    clear_all_artifact_caches()
    manifest = {
        "chunks": [
            {"id": "chk_1", "text_sha256": "aaa"},
            {"id": "chk_2", "text_sha256": "bbb"},
        ]
    }
    first = get_manifest_chunks_map("idx_1", "sha_1", manifest)
    second = get_manifest_chunks_map("idx_1", "sha_1", manifest)
    assert first is second
    assert first["chk_1"]["text_sha256"] == "aaa"
    assert first["chk_2"]["text_sha256"] == "bbb"


def test_source_text_passages_indexed_matches_original_order():
    clear_all_artifact_caches()
    docs = [
        {
            "ocr_run_id": "ocr_1",
            "pages": [
                {
                    "page_number": 1,
                    "blocks": [
                        {"evidence_id": "B1", "text": "Đoạn 1"},
                        {"evidence_id": "B2", "text": "Bảng", "table": {"rows": []}},
                        {"evidence_id": "B3", "text": "Đoạn 3"},
                    ],
                }
            ],
        }
    ]
    source = SimpleNamespace(citations={"ocr_1:B3": {}, "ocr_1:B1": {}, "ocr_1:B2": {}})
    result_cold = passages(source, docs, bundle_sha256="bnd_sha_1")
    result_warm = passages(source, docs, bundle_sha256="bnd_sha_1")
    assert result_cold == [
        {"citation": "ocr_1:B1", "text": "Đoạn 1", "position": "0"},
        {"citation": "ocr_1:B3", "text": "Đoạn 3", "position": "2"},
    ]
    assert result_warm == result_cold


def test_structure_records_cache_reuses_records_for_same_immutable_doc():
    clear_all_artifact_caches()
    doc = {
        "ocr_run_id": "ocr_1",
        "canonical_sha256": "can_sha_1",
        "pages": [
            {
                "page_number": 1,
                "blocks": [
                    {"evidence_id": "B1", "type": "title", "text": "Chương 1. Tổng quan"},
                    {"evidence_id": "B2", "type": "text", "text": "Nội dung bài giảng."},
                ],
            }
        ],
    }
    rows = [
        SimpleNamespace(
            id="chk_1",
            run_id="idx_1",
            input_id="inp_1",
            kind="paragraph",
            structure=None,
            citations={"ocr_1:B2": {"run_id": "ocr_1", "canonical_sha256": "can_sha_1"}},
        )
    ]
    first = _cached_records(rows, "inp_1", doc)
    second = _cached_records(rows, "inp_1", doc)
    assert first is second
    assert len(first) == 2


def test_clause_groups_only_scans_anchor_window_and_preserves_matches():
    def _row(idx: int, text: str):
        return SimpleNamespace(
            id=f"chk_{idx}",
            input_id="inp_1",
            ordinal=idx,
            kind="paragraph",
            text=f"T\nH\n{text}",
            citations={
                f"ocr_1:B{idx}": {
                    "run_id": "ocr_1",
                    "revision_id": "rev_1",
                    "canonical_sha256": "sha_1",
                    "kind": "block",
                    "path": f"pages[0].blocks[{idx}]",
                }
            },
            structure={"context": {"part": 0, "title": "T", "heading": "H"}},
        )

    rows = [
        _row(0, "Đoạn mở đầu bình thường."),
        _row(1, "1. Yêu cầu gồm:"),
        _row(2, "a) Điểm một."),
        _row(3, "b) Điểm hai."),
        _row(4, "Kết thúc."),
    ]
    matched = list(clause_groups(rows, {"chk_3"}))
    assert len(matched) == 1
    assert [r.id for r in matched[0]] == ["chk_1", "chk_2", "chk_3"]
    assert list(clause_groups(rows, {"chk_0"})) == []


def test_registered_bundle_hash_caches_validation_and_detects_annotation_changes(monkeypatch):
    from qnu.domains.knowledge.publication import evidence

    clear_all_artifact_caches()
    calls = []

    def fake_validate(annotations, content, documents):
        calls.append(len(annotations))

    monkeypatch.setattr("qnu.domains.knowledge.metadata.validate_annotations", fake_validate)
    bundle = evidence.VersionBundle(
        input_sha256="in",
        draft_sha256="dr",
        markdown_sha256="md",
        bundle_sha256="bnd_1",
        provenance={},
        content={},
        markdown=b"",
        documents=[],
    )
    ann_v1 = [{"target": "document", "values": {"data_year": 2025}, "evidence": []}]
    h1 = evidence.registered_bundle_hash(bundle, ann_v1)
    h2 = evidence.registered_bundle_hash(bundle, ann_v1)
    assert h1 == h2
    assert calls == [1]

    ann_v2 = [{"target": "document", "values": {"data_year": 2026}, "evidence": []}]
    h3 = evidence.registered_bundle_hash(bundle, ann_v2)
    assert h3 != h1
    assert calls == [1, 1]
