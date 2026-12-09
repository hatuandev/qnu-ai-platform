"""Unit tests for idempotent 4-way ModelOps seed/reset and gateway helper cleanup."""

from __future__ import annotations

from qnu.adapters.providers.openai_compatible import _strip_markdown_fence
from qnu.domains.modelops.diagnostics.playground import _extract_observed_model
from scripts.seed_local_modelops import LEGACY_9ROUTER_HOST, PROFILES, SeedProfile


def test_seed_profiles_strictly_separate_four_capabilities():
    """Each seed profile owns exactly one capability across chat, embedding, rerank, ocr."""
    assert len(PROFILES) == 4
    capabilities = [p.capability for p in PROFILES]
    assert capabilities == ["chat", "embedding", "rerank", "ocr"]
    # Connection names must be unique so each capability gets its own card.
    names = [p.name for p in PROFILES]
    assert len(set(names)) == 4
    # Legacy 9router proxy must never appear in default seed profiles.
    for profile in PROFILES:
        assert isinstance(profile, SeedProfile)
        assert LEGACY_9ROUTER_HOST not in profile.name.lower()
        assert LEGACY_9ROUTER_HOST not in profile.base_url.lower()


def test_seed_profiles_keep_expected_models_and_protocols():
    by_cap = {p.capability: p for p in PROFILES}
    assert by_cap["chat"].model_name == "qwen3.8-27b-q4"
    assert by_cap["embedding"].model_name == "bge-m3"
    assert by_cap["rerank"].model_name == "bge-reranker-v2-m3"
    assert by_cap["ocr"].model_name == "mineru"
    assert by_cap["ocr"].api_type == "mineru"


def test_extract_observed_model_handles_valid_and_invalid_payloads():
    assert _extract_observed_model('{"model": "qwen3.8-27b-q4", "choices": []}') == "qwen3.8-27b-q4"
    assert _extract_observed_model('{"model": 123}') is None
    assert _extract_observed_model("not-json") is None
    assert _extract_observed_model(None) is None
    assert _extract_observed_model("") is None


def test_strip_markdown_fence_unwraps_code_blocks_safely():
    fenced = '```json\n{"answer": "ok"}\n```'
    assert _strip_markdown_fence(fenced) == '{"answer": "ok"}'
    plain = '{"answer": "ok"}'
    assert _strip_markdown_fence(plain) == plain
