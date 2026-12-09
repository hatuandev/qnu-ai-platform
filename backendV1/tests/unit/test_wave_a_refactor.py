"""Regression and byte-identity tests for Phase A (text normalization, drafting, direct_chat, packing)."""

from __future__ import annotations

import hashlib
import unicodedata
from unittest.mock import patch

from qnu.domains.conversations.direct_chat import (
    build_incomplete_draft_retry_messages,
    extract_direct_text,
    finalize_direct_draft,
    finalize_rag_draft,
)
from qnu.domains.conversations.document_export import DocumentDraft
from qnu.domains.knowledge import document_identity
from qnu.domains.knowledge.index import edges, hybrid
from qnu.domains.ocr.review import preflight
from qnu.domains.rag.answer import (
    cells,
    decomposition,
    drafting,
    intent_router,
    packing,
    rewriter,
)
from qnu.domains.rag.answer.schemas import AnswerRequest, EvidenceSource
from qnu.platform.text import (
    fold_vn,
    normalize_nfc,
    normalize_nfc_lower,
    strip_diacritics,
    strip_diacritics_lower,
)
from qnu.ports.chat_model import ChatMessage


def test_shared_vietnamese_text_helpers_and_aliases() -> None:
    sample = "  Điểm   chuẩn   Vật   lý  ĐHQN  "
    nfd_sample = unicodedata.normalize("NFD", sample)

    assert normalize_nfc(sample) == "Điểm chuẩn Vật lý ĐHQN"
    assert normalize_nfc(nfd_sample) == "Điểm chuẩn Vật lý ĐHQN"
    assert normalize_nfc_lower(sample) == "điểm chuẩn vật lý đhqn"
    assert strip_diacritics("ĐHQN - Công nghệ Thông tin") == "DHQN - Cong nghe Thong tin"
    assert strip_diacritics_lower("Điểm sàn xét học bạ ĐHQN") == "diem san xet hoc ba dhqn"
    assert fold_vn("Vật lý và Toán học ĐHQN") == "vat li va toan hoc dhqn"
    assert fold_vn("Vật lí và Toán học ĐHQN") == "vat li va toan hoc dhqn"

    # All migrated modules delegate to the shared platform helpers.
    assert edges.fold_vn is fold_vn
    assert document_identity._fold_ascii is strip_diacritics
    assert cells._fold_diacritics is strip_diacritics
    assert cells._normalized is normalize_nfc_lower
    assert hybrid._strip_vietnamese_diacritics is strip_diacritics_lower
    assert preflight._fold_shape is strip_diacritics_lower
    assert decomposition._normalize_text is normalize_nfc_lower
    assert intent_router._normalize_text is normalize_nfc_lower
    assert rewriter._normalize_text is normalize_nfc


def test_drafting_prompt_sections_preserve_exact_bytes() -> None:
    expected_hashes = {
        "SYSTEM_PROMPT": "6d21d519443c3fbb9c0ceb024da4932246429a370b41f942b3c90e8a6779091e",
        "_COMPACT_TAIL_FORMAT": "92582019a805c10f43945793e93ac05a342d803d9bea00643ef5797bbf35f277",
        "_COMPACT_TAIL_FORMAT_PUBLIC": "e833dd81f8df0e46a0258fb646cbdc5e20bdf29cffbc3f06e0ac31c73a4bd111",
        "table_full": "d154feef53a4ab551ff5c4e2ca7722ce1ba665bfc562ed844488d3a5b6951446",
        "table_unselectable": "872d248dda8c712562243d0dd788b5c80a4ae737e0202a40683460fcffcd6935",
        "computed": "dcef2b82c8ac55c1bdf529eda0521580ef958b90f321fb58e4d2b7160af1c062",
        "dialogue_full": "eee14ae00272efea03a613d3e6007baef9bfec9f5e10725a276ccfd3a76a7af9",
        "dialogue_no_facts": "8f9bbe3406922db535381bf2ae1bf5b437bc0646043ce09f52c5969e2047d4d1",
    }
    actual = {
        "SYSTEM_PROMPT": drafting.SYSTEM_PROMPT,
        "_COMPACT_TAIL_FORMAT": drafting._COMPACT_TAIL_FORMAT,
        "_COMPACT_TAIL_FORMAT_PUBLIC": drafting._COMPACT_TAIL_FORMAT_PUBLIC,
        **drafting._SYSTEM_SECTIONS,
    }
    for key, expected in expected_hashes.items():
        digest = hashlib.sha256(actual[key].encode("utf-8")).hexdigest()
        assert digest == expected, f"Prompt section {key} changed bytes unexpectedly"


def test_direct_chat_helpers_extract_retry_and_finalize_drafts() -> None:
    assert extract_direct_text('{"answer": "Xin chào bạn!"}') == "Xin chào bạn!"
    assert extract_direct_text("{}") == ""
    assert extract_direct_text('{"answer": "", "text": null}') == ""

    base_msgs = [ChatMessage(role="user", content="Soạn đơn xin nghỉ phép")]
    assert build_incomplete_draft_retry_messages(
        base_msgs, "Tôi sẽ soạn cho bạn:", incomplete_preamble=False
    ) == base_msgs
    retried = build_incomplete_draft_retry_messages(
        base_msgs, "Tôi sẽ soạn cho bạn:", incomplete_preamble=True
    )
    assert len(retried) == 3
    assert "<<<DOCUMENT" in retried[-1].content

    prior_draft = DocumentDraft(
        title="Đơn xin nghỉ phép",
        layout="administrative",
        markdown="# ĐƠN XIN NGHỈ PHÉP\n\nKính gửi: Ban Giám hiệu.",
        preferred_format="docx",
    )
    # Disabled format strips markers and refuses cleanly.
    txt_disabled, draft_disabled = finalize_direct_draft(
        '<<<DOCUMENT title="Đơn" format="pdf">>>Nội dung<<<END_DOCUMENT>>>',
        "Xuất file pdf giúp mình",
        ["docx"],
        prior_draft,
    )
    assert draft_disabled is None
    assert "PDF" in txt_disabled.upper()

    # Reuses active draft when user asks to export in an enabled format without re-emitting markers.
    txt_reuse, draft_reuse = finalize_direct_draft(
        "Mình đã chuẩn bị sẵn bản Word để bạn tải về.",
        "Xuất file docx cho mình nhé",
        ["docx", "pdf"],
        prior_draft,
    )
    assert draft_reuse is not None
    assert draft_reuse.preferred_format == "docx"
    assert "Word" in txt_reuse

    # RAG finalization keeps answer_override=None when no <<< markers appear.
    rag_override, rag_draft = finalize_rag_draft(
        "Điểm chuẩn ngành CNTT là 24,5 điểm.",
        "Điểm chuẩn ngành CNTT?",
        ["docx"],
        None,
        allow_draft=True,
    )
    assert rag_override is None
    assert rag_draft is None


def test_packing_batch_trim_preserves_exact_order_with_fewer_rebuilds() -> None:
    def _make_source(idx: int, body: str) -> EvidenceSource:
        return EvidenceSource(
            evidence_id=f"E{idx}",
            chunk_id=f"chk_{idx}",
            document_id="doc_1",
            version_id="ver_1",
            publication_decision_id="pub_1",
            score=1.0 - idx * 0.05,
            kind="paragraph",
            text=body,
            citations={"p": idx},
            structure={},
        )

    primary = _make_source(1, "Nội dung chính bắt buộc giữ lại.")
    optionals = [_make_source(i, f"Đoạn phụ {i}: " + ("Thông tin bổ sung. " * 25)) for i in range(2, 14)]
    sources = [primary, *optionals]
    context = {
        "primary_ids": [primary.chunk_id],
        "added": [
            {"chunk_id": s.chunk_id, "kind": "neighbor", "primary_chunk_id": primary.chunk_id}
            for s in optionals
        ],
    }
    req = AnswerRequest(question="Hỏi quy định?", context_max_bytes=2200)

    call_count = 0
    real_messages_for = packing.messages_for

    def _counting_messages_for(*args, **kwargs):
        nonlocal call_count
        call_count += 1
        return real_messages_for(*args, **kwargs)

    with patch.object(packing, "messages_for", side_effect=_counting_messages_for):
        messages, _cells, _evidence, size, skipped = packing.pack_messages(
            req,
            sources,
            context,
        )

    assert size <= req.context_max_bytes
    assert messages[-1].content
    # Exact eviction order: worst index (chk_13) evicted first, primary kept.
    assert primary.chunk_id in [s.chunk_id for s in sources]
    assert skipped[0] == "chk_13"
    assert skipped == [f"chk_{i}" for i in range(13, 13 - len(skipped), -1)]
    # Batching cuts ~10+ single-step rebuilds down to <= 3 passes.
    assert len(skipped) >= 6
    assert call_count <= 3
