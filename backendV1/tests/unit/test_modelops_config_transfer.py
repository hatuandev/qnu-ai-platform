"""Unit tests for ModelOps configuration export/import (no plaintext secret leakage)."""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from qnu.domains.identity.actor import AuthActor
from qnu.domains.modelops import config_transfer
from qnu.domains.modelops.models import ModelDefaults, Provider, ProviderKey


def _admin() -> AuthActor:
    return AuthActor(
        username="dev@qnu.edu.vn",
        actor_id="act_admin",
        roles=["admin"],
        permissions=["ai.admin", "ai.models.manage"],
    )


@pytest.mark.asyncio
async def test_export_config_omits_plaintext_secrets_and_maps_defaults_by_name(monkeypatch):
    conn = Provider(
        id="prv_conn_1",
        is_connection=True,
        parent_id=None,
        name="QNU AI Chat (LLM)",
        provider_type="openai_compatible",
        base_url="http://127.0.0.1:8000/v1",
        model_name="__connection__",
        capabilities=["chat"],
        is_active=True,
        priority=1,
        timeout_seconds=120,
        extra_config={"max_concurrency": 5, "api_key_debug": "should_be_stripped"},
    )
    model = Provider(
        id="prv_mdl_1",
        is_connection=False,
        parent_id="prv_conn_1",
        name="QNU AI Chat (LLM) · qwen3.8-27b-q4",
        provider_type="openai_compatible",
        base_url="http://127.0.0.1:8000/v1",
        model_name="qwen3.8-27b-q4",
        capabilities=["chat"],
        is_active=True,
        priority=1,
        timeout_seconds=120,
        extra_config={"max_context_tokens": 32768},
    )
    key = ProviderKey(
        id="key_1",
        provider_id="prv_conn_1",
        name="primary",
        secret_encrypted="enc_super_secret_blob",
        masked_hint="****1234",
        status="active",
        priority=1,
    )
    defaults = ModelDefaults(
        id="system",
        chat_provider_id="prv_mdl_1",
        chat_model="qwen3.8-27b-q4",
    )

    scalars_calls = [
        SimpleNamespace(all=lambda: [conn, model]),
        SimpleNamespace(all=lambda: [key]),
    ]
    db = SimpleNamespace(
        scalars=AsyncMock(side_effect=scalars_calls),
        get=AsyncMock(return_value=defaults),
        add=lambda obj: None,
        commit=AsyncMock(),
    )

    bundle = await config_transfer.export_config(db, _admin())
    dumped = json.dumps(bundle.model_dump(mode="json"), ensure_ascii=False)

    assert bundle.schema_version == config_transfer.CONFIG_SCHEMA_VERSION
    assert len(bundle.connections) == 1
    assert len(bundle.models) == 1
    assert bundle.models[0].parent_name == "QNU AI Chat (LLM)"
    assert bundle.defaults.chat_provider_name == "QNU AI Chat (LLM) · qwen3.8-27b-q4"
    assert bundle.connections[0].keys[0].api_key is None
    assert bundle.connections[0].keys[0].masked_hint == "****1234"
    assert "enc_super_secret_blob" not in dumped
    assert "should_be_stripped" not in dumped


@pytest.mark.asyncio
async def test_import_config_dry_run_and_apply_merge_preserves_existing_keys(monkeypatch):
    existing_conn = Provider(
        id="prv_conn_existing",
        is_connection=True,
        parent_id=None,
        name="QNU AI Chat (LLM)",
        provider_type="openai_compatible",
        base_url="http://old-host/v1",
        model_name="__connection__",
        capabilities=["chat"],
        is_active=True,
        priority=5,
        timeout_seconds=60,
        extra_config={},
    )
    existing_key = ProviderKey(
        id="key_existing",
        provider_id="prv_conn_existing",
        name="primary",
        secret_encrypted="enc_keep_me",
        masked_hint="****9999",
        status="active",
        priority=1,
    )
    defaults_row = ModelDefaults(id="system")

    bundle = config_transfer.ModelOpsConfigBundle(
        connections=[
            config_transfer.ExportedConnection(
                name="QNU AI Chat (LLM)",
                provider_type="openai_compatible",
                base_url="http://new-host/v1",
                capabilities=["chat"],
                timeout_seconds=180,
                keys=[config_transfer.ExportedKeyItem(name="primary", has_secret=True, api_key=None)],
            ),
            config_transfer.ExportedConnection(
                name="Gemini Cloud",
                provider_type="gemini",
                base_url="https://generativelanguage.googleapis.com",
                capabilities=["chat"],
                keys=[config_transfer.ExportedKeyItem(name="gemini-1", has_secret=True, api_key=None)],
            ),
        ],
        models=[
            config_transfer.ExportedModel(
                name="QNU AI Chat (LLM) · qwen3.8-27b-q4",
                parent_name="QNU AI Chat (LLM)",
                provider_type="openai_compatible",
                base_url="http://new-host/v1",
                model_name="qwen3.8-27b-q4",
                capabilities=["chat"],
            )
        ],
        defaults=config_transfer.ExportedDefaults(
            chat_provider_name="QNU AI Chat (LLM) · qwen3.8-27b-q4",
            chat_model="qwen3.8-27b-q4",
        ),
    )

    added: list[object] = []
    db = SimpleNamespace(
        scalars=AsyncMock(
            side_effect=[
                SimpleNamespace(all=lambda: [existing_conn]),
                SimpleNamespace(all=lambda: [existing_key]),
            ]
        ),
        get=AsyncMock(return_value=defaults_row),
        add=added.append,
        flush=AsyncMock(),
        commit=AsyncMock(),
    )

    # 1. Dry run must not mutate DB
    dry = await config_transfer.import_config(
        db,
        config_transfer.ConfigImportRequest(config=bundle, mode="merge", dry_run=True),
        _admin(),
    )
    assert dry.dry_run is True
    assert dry.connections_updated == ["QNU AI Chat (LLM)"]
    assert dry.connections_created == ["Gemini Cloud"]
    assert dry.models_created == ["QNU AI Chat (LLM) · qwen3.8-27b-q4"]
    assert dry.providers_needing_keys == ["Gemini Cloud"]  # existing conn keeps its key!
    assert existing_conn.base_url == "http://old-host/v1"
    assert added == []

    # 2. Apply merge updates existing, creates missing, and binds defaults
    db.scalars = AsyncMock(
        side_effect=[
            SimpleNamespace(all=lambda: [existing_conn]),
            SimpleNamespace(all=lambda: [existing_key]),
        ]
    )
    applied = await config_transfer.import_config(
        db,
        config_transfer.ConfigImportRequest(config=bundle, mode="merge", dry_run=False),
        _admin(),
    )
    assert applied.dry_run is False
    assert existing_conn.base_url == "http://new-host/v1"
    assert existing_conn.timeout_seconds == 180
    assert defaults_row.chat_model == "qwen3.8-27b-q4"
    assert defaults_row.chat_provider_id is not None
    assert db.commit.await_count == 1


@pytest.mark.asyncio
async def test_export_with_secrets_requires_valid_password_and_roundtrips_keys(monkeypatch):
    from qnu.domains.identity.dev_gate import DEV_ADMIN_ACTOR_ID
    from qnu.platform.crypto import encrypt
    from qnu.platform.errors import AppException

    admin = AuthActor(
        username="dev.admin",
        actor_id=DEV_ADMIN_ACTOR_ID,
        roles=["AI.Admin"],
        permissions=["ai.access.admin", "ai.models.manage"],
    )
    conn = Provider(
        id="prv_conn_1",
        is_connection=True,
        parent_id=None,
        name="QNU AI Chat (LLM)",
        provider_type="openai_compatible",
        base_url="http://127.0.0.1:8000/v1",
        model_name="__connection__",
        capabilities=["chat"],
        is_active=True,
        priority=1,
        timeout_seconds=120,
        extra_config={},
    )
    model = Provider(
        id="prv_mdl_1",
        is_connection=False,
        parent_id="prv_conn_1",
        name="QNU AI Chat (LLM) · qwen3.8-27b-q4",
        provider_type="openai_compatible",
        base_url="http://127.0.0.1:8000/v1",
        model_name="qwen3.8-27b-q4",
        capabilities=["chat"],
        is_active=True,
        priority=1,
        timeout_seconds=120,
        extra_config={},
    )
    key = ProviderKey(
        id="key_1",
        provider_id="prv_conn_1",
        name="QNU API Key",
        secret_encrypted=encrypt("sk-qnu-live-test-key-9999"),
        masked_hint="****9999",
        status="active",
        priority=1,
    )
    defaults = ModelDefaults(
        id="system",
        chat_provider_id="prv_mdl_1",
        chat_model="qwen3.8-27b-q4",
        document_concurrency={"prv_mdl_1": 2},
    )

    monkeypatch.setattr(
        "qnu.domains.identity.dev_gate.get_settings",
        lambda: SimpleNamespace(DEV_ACCESS_PASSWORD="correct-dev-password"),
    )

    db = SimpleNamespace(
        scalars=AsyncMock(
            side_effect=[
                SimpleNamespace(all=lambda: [conn, model]),
                SimpleNamespace(all=lambda: [key]),
            ]
        ),
        get=AsyncMock(return_value=defaults),
        add=lambda obj: None,
        commit=AsyncMock(),
    )

    # 1. Wrong password must fail with 403 invalid_password (not 401)
    with pytest.raises(AppException) as exc_info:
        await config_transfer.export_config(
            db, admin, include_secrets=True, password="wrong-password"
        )
    assert exc_info.value.status_code == 403
    assert exc_info.value.code == "invalid_password"

    # 2. Correct password exports decrypted api_key and portable document_concurrency
    bundle = await config_transfer.export_config(
        db, admin, include_secrets=True, password="correct-dev-password"
    )
    assert bundle.connections[0].keys[0].api_key == "sk-qnu-live-test-key-9999"
    assert bundle.defaults.document_concurrency == {"QNU AI Chat (LLM) · qwen3.8-27b-q4": 2}

    # 3. Re-importing in merge mode updates existing key in place (no duplicates)
    added: list[object] = []
    db_import = SimpleNamespace(
        scalars=AsyncMock(
            side_effect=[
                SimpleNamespace(all=lambda: [conn, model]),
                SimpleNamespace(all=lambda: [key]),
            ]
        ),
        get=AsyncMock(return_value=defaults),
        add=added.append,
        flush=AsyncMock(),
        commit=AsyncMock(),
    )
    report = await config_transfer.import_config(
        db_import,
        config_transfer.ConfigImportRequest(config=bundle, mode="merge", dry_run=False),
        admin,
    )
    assert report.keys_imported == 1
    assert not any(isinstance(item, ProviderKey) for item in added)
    assert defaults.document_concurrency == {"prv_mdl_1": 2}
