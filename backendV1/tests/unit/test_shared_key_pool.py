"""Unit tests for Shared Key Pool (shared_key_owner_id) resolution and contracts."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from qnu.domains.modelops.connections.schemas import ConnectionUpdate
from qnu.domains.modelops.keys.scope import (
    SHARED_KEY_OWNER_KEY,
    credential_owner,
    shared_key_owner_id,
)


def _mock_db(records: dict[str, SimpleNamespace]):
    async def _get(_model, key):
        return records.get(key)

    async def _scalars(stmt):
        # Extract the target Provider.id from the WHERE clause parameter.
        params = stmt.compile().params
        target_id = next(iter(params.values()))
        row = records[target_id]
        return SimpleNamespace(one=lambda: row)

    return SimpleNamespace(get=AsyncMock(side_effect=_get), scalars=AsyncMock(side_effect=_scalars))


@pytest.mark.asyncio
async def test_credential_owner_follows_compatible_shared_key_owner_for_connection_and_model():
    url = "https://api.cloudflare.com/client/v4/accounts/{ACCOUNT_ID}/ai/v1"
    root = SimpleNamespace(
        id="conn_chat",
        parent_id=None,
        is_connection=True,
        provider_type="openai_compatible",
        base_url=url,
        extra_config={},
    )
    embed_conn = SimpleNamespace(
        id="conn_embed",
        parent_id=None,
        is_connection=True,
        provider_type="openai_compatible",
        base_url=url + "/",
        extra_config={SHARED_KEY_OWNER_KEY: "conn_chat"},
    )
    embed_model = SimpleNamespace(
        id="mod_bge_m3",
        parent_id="conn_embed",
        is_connection=False,
        provider_type="openai_compatible",
        base_url=url,
        extra_config={},
    )
    db = _mock_db({"conn_chat": root, "conn_embed": embed_conn, "mod_bge_m3": embed_model})

    assert shared_key_owner_id(embed_conn) == "conn_chat"
    assert (await credential_owner(db, "conn_embed")).id == "conn_chat"
    assert (await credential_owner(db, "mod_bge_m3")).id == "conn_chat"
    assert (await credential_owner(db, "conn_chat")).id == "conn_chat"


@pytest.mark.asyncio
async def test_credential_owner_ignores_incompatible_endpoint_or_provider_type():
    root_gemini = SimpleNamespace(
        id="conn_gemini",
        parent_id=None,
        is_connection=True,
        provider_type="openai_compatible",
        base_url="https://generativelanguage.googleapis.com/v1beta/openai",
        extra_config={},
    )
    cf_conn = SimpleNamespace(
        id="conn_cf",
        parent_id=None,
        is_connection=True,
        provider_type="openai_compatible",
        base_url="https://api.cloudflare.com/client/v4/accounts/{ACCOUNT_ID}/ai/v1",
        extra_config={SHARED_KEY_OWNER_KEY: "conn_gemini"},
    )
    db = _mock_db({"conn_gemini": root_gemini, "conn_cf": cf_conn})

    # Mismatched base_url must fall back safely to the connection's own key owner.
    assert (await credential_owner(db, "conn_cf")).id == "conn_cf"


def test_connection_update_accepts_link_and_unlink_shared_key_owner():
    linked = ConnectionUpdate(shared_key_owner_id="prv_fcc41050a6d4")
    assert linked.shared_key_owner_id == "prv_fcc41050a6d4"
    assert "shared_key_owner_id" in linked.model_fields_set

    unlinked = ConnectionUpdate(shared_key_owner_id=None)
    assert unlinked.shared_key_owner_id is None
    assert "shared_key_owner_id" in unlinked.model_fields_set


@pytest.mark.asyncio
async def test_find_primary_shared_key_owner_picks_compatible_root_with_most_keys():
    from datetime import UTC, datetime

    from qnu.domains.modelops.connections.service import _find_primary_shared_key_owner

    url = "https://generativelanguage.googleapis.com/v1beta/openai"
    t1 = datetime(2026, 1, 1, tzinfo=UTC)
    t2 = datetime(2026, 1, 2, tzinfo=UTC)
    root_empty = SimpleNamespace(
        id="conn_empty",
        is_connection=True,
        provider_type="openai_compatible",
        base_url=url,
        extra_config={},
        created_at=t1,
    )
    root_main = SimpleNamespace(
        id="conn_main",
        is_connection=True,
        provider_type="openai_compatible",
        base_url=url + "/",
        extra_config={},
        created_at=t2,
    )
    secondary = SimpleNamespace(
        id="conn_ocr",
        is_connection=True,
        provider_type="openai_compatible",
        base_url=url,
        extra_config={SHARED_KEY_OWNER_KEY: "conn_main"},
        created_at=t2,
    )
    other_url = SimpleNamespace(
        id="conn_other",
        is_connection=True,
        provider_type="openai_compatible",
        base_url="https://api.openai.com/v1",
        extra_config={},
        created_at=t1,
    )
    db = SimpleNamespace(
        scalars=AsyncMock(
            return_value=SimpleNamespace(all=lambda: [root_empty, root_main, secondary, other_url])
        ),
        execute=AsyncMock(
            return_value=SimpleNamespace(all=lambda: [("conn_main", 10)])
        ),
    )

    owner_id = await _find_primary_shared_key_owner(
        db,
        provider_type="openai_compatible",
        base_url=url,
        exclude_id="conn_new",
    )
    assert owner_id == "conn_main"
