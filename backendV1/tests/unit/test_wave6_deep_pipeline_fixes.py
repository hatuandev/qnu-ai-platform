"""Regression tests for Wave 6 deep-pipeline fixes across 11 production modules."""

from __future__ import annotations

import copy
import unicodedata

from qnu.adapters.providers import openai_compatible as oai
from qnu.domains.conversations import guardrails, memory
from qnu.domains.conversations.rewriting import _fast_social_reply
from qnu.domains.knowledge.index import abbreviations
from qnu.domains.rag.answer import (
    confusable_siblings,
    drafting,
    reasoning,
    rewriter,
    rule_constraints,
    selection,
    semantic_cache,
)
from qnu.domains.rag.answer.schemas import EvidenceSource


def _nfd(text: str) -> str:
    return unicodedata.normalize("NFD", text)


def _src(eid: str = "E1", text: str = "Điều 21. Kỷ luật sinh viên.", structure: dict | None = None) -> EvidenceSource:
    return EvidenceSource(
        evidence_id=eid,
        chunk_id=f"chk_{eid}",
        score=0.95,
        kind="paragraph",
        citations={"run:1": {"page": 1}},
        collection_id="col_test",
        document_id="doc_1",
        version_id="ver_1",
        publication_decision_id="pub_1",
        source_title="Thông tư 40/2026/TT-BGDĐT",
        text=text,
        structure=structure or {},
    )


def test_openai_compatible_preserves_property_names_and_validates_nullable_schemas():
    schema = {
        "$defs": {
            "Doc": {
                "type": "object",
                "title": "DocMeta",
                "properties": {
                    "title": {"type": "string", "title": "Tiêu đề", "maxLength": 200},
                    "default": {"type": "string"},
                    "pattern": {"type": "string"},
                    "minimum": {"type": "number"},
                    "maximum": {"type": "number"},
                },
                "required": ["title", "default", "pattern", "minimum", "maximum"],
            }
        },
        "type": "object",
        "properties": {
            "doc": {"$ref": "#/$defs/Doc"},
            "lookups": {"type": "array", "items": {"type": "string"}, "maxItems": 0},
            "items": {"type": "array", "items": {"type": "string"}, "maxItems": 50},
        },
        "required": ["doc"],
    }
    snap = copy.deepcopy(schema)
    cleaned = oai.sanitize_provider_schema(schema)
    assert schema == snap
    doc_props = cleaned["properties"]["doc"]["properties"]
    for key in ("title", "default", "pattern", "minimum", "maximum"):
        assert key in doc_props
    assert "title" not in doc_props["title"]
    assert "maxLength" not in doc_props["title"]
    assert cleaned["properties"]["lookups"]["maxItems"] == 0
    assert "maxItems" not in cleaned["properties"]["items"]

    nullable_schema = {
        "type": "object",
        "properties": {
            "status": {"type": "string"},
            "message": {"anyOf": [{"type": "string"}, {"type": "null"}]},
            "count": {"type": ["integer", "null"]},
        },
        "required": ["status", "message"],
        "additionalProperties": False,
    }
    ok1, _, _ = oai.validate_structured_json('<think>check</think>\n{"status":"answered","message":null,"count":3}', nullable_schema)
    assert ok1 is True
    ok2, _, _ = oai.validate_structured_json('{"status":"answered","message":123}', nullable_schema)
    assert ok2 is False
    ok3, _, _ = oai.validate_structured_json('{"status":"answered","message":null,"count":"bad"}', nullable_schema)
    assert ok3 is False


def test_reasoning_handles_think_tags_multiple_blocks_and_statements_first_json():
    sources = [_src("E1")]
    raw_think = '<think>Xét tập {A, B} và {"status":"insufficient_evidence"}</think>\n{"status":"answered","statements":[{"text":"Có 4 hình thức.","evidence_ids":["E1"]}],"lookups":[],"assessment":[]}'
    ans1 = drafting.parse_answer(raw_think, sources)
    assert ans1.status == "answered"

    raw_unclosed = '<phan_tich>Xét {A, B}\n{"statements":[{"text":"Có 4 hình thức.","evidence_ids":["E1"]}],"status":"answered","lookups":[],"assessment":[]}'
    ans2 = drafting.parse_answer(raw_unclosed, sources)
    assert ans2.status == "answered"

    r_multi, a_multi = reasoning.split_reasoning_and_answer("<phan_tich>B1</phan_tich><phan_tich>B2</phan_tich>Đáp án.")
    assert "B1" in r_multi and "B2" in r_multi and a_multi == "Đáp án."

    r_orphan, a_orphan = reasoning.split_reasoning_and_answer('Suy luận {x}</think>\n{"status":"answered"}')
    assert r_orphan == "Suy luận {x}" and a_orphan == '{"status":"answered"}'


def test_memory_tracks_circulars_rejects_fake_names_scores_combs_and_handles_dict_turns():
    for text, expected in (
        ("Theo Thông tư 40/2026/TT-BGDĐT, quy định gì?", "40/2026"),
        ("TT 06/2026 quy định điểm ưu tiên.", "06/2026"),
        ("Nghị định 152/2025/NĐ-CP quy định khen thưởng.", "152/2025"),
        ("Văn bản 08/2026/TT-BGDĐT quy định gì?", "08/2026"),
    ):
        docs = memory._extract_doc_references(text)
        assert any(expected in d for d in docs), f"Missed {expected} in {docs}"

    for fake_name_q in (
        "Em là sinh viên năm nhất muốn hỏi học phí",
        "Tôi là cựu sinh viên muốn cấp lại bằng",
        "Em là thí sinh tự do đạt 25 điểm",
        "Tôi là giảng viên cơ hữu hỏi về TT 07",
    ):
        assert memory.extract_user_session_facts([{"question": fake_name_q}])["user_name"] is None
    assert memory.extract_user_session_facts([{"question": "Em là Minh, hỏi học phí"}])["user_name"] == "Minh"

    for fake_score_q in (
        "Điểm chuẩn năm 2025 là 24,5 điểm phải không?",
        "Ngưỡng đầu vào 19 điểm của ngành sư phạm?",
        "Sinh viên bị trừ 5 điểm rèn luyện?",
    ):
        assert memory.extract_user_session_facts([{"question": fake_score_q}])["user_score"] is None
    assert memory.extract_user_session_facts([{"question": "Em thi được 25,5 điểm khối A00"}])["user_score"] == "25.5"

    assert memory.extract_user_session_facts([{"question": "Biểu B01 trong Thông tư 20/2026"}])["user_combination"] is None
    assert memory.extract_user_session_facts([{"question": "Em xét tổ hợp D07"}])["user_combination"] == "D07"

    f_dict = memory.extract_user_session_facts([{"question": "Học phí ngành Công nghệ thông tin mã 7480201 năm 2025?"}])
    assert f_dict["target_major"] == "Công nghệ thông tin"
    assert f_dict["target_major_code"] == "7480201"
    assert f_dict["target_year"] == "2025"


def test_rewriter_preserves_circular_doc_numbers_and_never_rips_embedded_years():
    r1, _ = rewriter.rewrite_contextual_query(
        "Còn thời hạn hiệu lực của mức cảnh cáo là bao lâu?",
        [("Theo Thông tư 40/2026/TT-BGDĐT, kỷ luật sinh viên gồm những mức nào?", "Gồm 4 mức.")],
    )
    assert "40/2026" in r1 and "40//" not in r1

    r2, _ = rewriter.rewrite_contextual_query(
        "Hiệu lực của thông tư này từ ngày nào?",
        [("Thông tư 06/2026/TT-BGDĐT quy định tuyển thẳng thế nào?", "HSG quốc gia được tuyển thẳng.")],
    )
    assert "06/2026" in r2

    r3, _ = rewriter.rewrite_contextual_query(
        "Còn Tiêu chuẩn 7 thì sao?",
        [
            ("Thông tư 20/2026/TT-BGDĐT gồm mấy tiêu chuẩn?", "Gồm 25 tiêu chuẩn."),
            ("Tiêu chuẩn 1 gồm những tiêu chí nào?", "Gồm 5 tiêu chí."),
        ],
    )
    assert "20/2026" in r3

    r4, _ = rewriter.rewrite_contextual_query(
        "Tiêu chí 2.5 khác gì so với tiêu chí trước?",
        [("Tiêu chí 2.4 của Quyết định 4740/QĐ-BGDĐT quy định gì?", "Gồm các phân hệ.")],
    )
    assert "2.4" in r4 and "2.5" in r4


def test_semantic_cache_fast_social_and_guardrails_contact_detection():
    assert "am-0007" in semantic_cache.normalize_for_semantic_cache("Mã công việc AM-0007 gồm gì?")
    assert "kv2-nt" in semantic_cache.normalize_for_semantic_cache("Điểm ưu tiên KV2-NT là bao nhiêu?")
    assert semantic_cache.normalize_for_semantic_cache("Nộp hồ sơ trễ được không ạ?") != semantic_cache.normalize_for_semantic_cache("Nộp hồ sơ trễ")

    assert _fast_social_reply(_nfd("Xin chào!"), "Trợ lý QNU") is not None
    assert _fast_social_reply(_nfd("Cảm ơn bạn."), "Trợ lý QNU") is not None

    assert set(guardrails.violations("Gọi 0256.3846156 để được hỗ trợ.")) == {"figures", "contact"}
    assert set(guardrails.violations("Hotline +84 256 384 6156.")) == {"figures", "contact"}


def test_abbreviations_selection_confusables_and_rule_constraints_nfd_and_nested():
    cat = {
        "version": abbreviations.VERSION,
        "definitions": [
            {"alias": "CSĐT", "expansion": "Cơ sở đào tạo", "citation": "r1:b1", "quote": "Cơ sở đào tạo (CSĐT)"},
            {"alias": "CSĐT", "expansion": "cơ sở đào tạo", "citation": "r2:b2", "quote": "cơ sở đào tạo (CSĐT)"},
        ],
        "truncated": False,
    }
    _, trace = abbreviations.expand("Trách nhiệm của CSĐT là gì?", cat)
    assert trace["ambiguous"] == [] and len(trace["applied"]) == 1

    mined = abbreviations.parenthetical(
        {"citations": {"ocr1:b1": {}}},
        [{"ocr_run_id": "ocr1", "pages": [{"blocks": [{"evidence_id": "b1", "text": _nfd("Cơ sở đào tạo (CSĐT) và Ứng dụng (ƯD).")}]}]}],
    )
    assert {"CSĐT", "ƯD"} <= {e["alias"] for e in mined}

    needs = selection.question_needs(_nfd("So sánh điều kiện xét tuyển thẳng và liệt kê các hồ sơ?"))
    assert needs["comparison"] and needs["condition"] and needs["enumeration"]

    s_conf = _src(
        "E1",
        text="Bảng điểm chuẩn.",
        structure={"rows": [[{"text": "7480201"}, {"text": "CNTT"}], [{"text": "7480202"}, {"text": "ATTT"}]]},
    )
    hits = confusable_siblings.scan_for_confusables("Điểm chuẩn 7480201?", [s_conf])
    assert hits and "7480202" in hits[0]["siblings"]

    rc = rule_constraints.extract_rule_constraints_from_text(
        _nfd("Đối với sinh viên vi phạm, không được xét học bổng trừ trường hợp đặc biệt.")
    )
    assert rc is not None and rc.prohibitions and rc.exceptions
