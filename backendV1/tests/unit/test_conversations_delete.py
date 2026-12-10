"""Unit tests for deleting owned conversations via DELETE /conversations/{conversation_id}."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from qnu.domains.conversations import router, service
from qnu.domains.identity.actor import AuthActor
from qnu.platform.errors import EntityNotFound


def _actor(sub: str = "usr_owner") -> AuthActor:
    return AuthActor(subject=sub, username=sub, roles=("member",))


@pytest.mark.asyncio
async def test_remove_conversation_deletes_turns_then_row_and_records_event():
    db = AsyncMock()
    actor = _actor()
    conv = SimpleNamespace(
        id="cnv_123",
        workspace_id="ws_1",
        assistant_id="ast_1",
    )

    with (
        patch.object(service, "owned", AsyncMock(return_value=conv)) as mock_owned,
        patch.object(service, "cancel_related_jobs", AsyncMock(return_value=1)) as mock_cancel,
        patch.object(service, "record_workspace_event", AsyncMock()) as mock_event,
    ):
        await service.remove(db, actor, "ws_1", "cnv_123")

    mock_owned.assert_awaited_once_with(db, actor, "ws_1", "cnv_123")
    mock_cancel.assert_awaited_once_with(db, "ws_1", "conversation", conv)
    db.execute.assert_awaited_once()
    db.delete.assert_awaited_once_with(conv)
    mock_event.assert_awaited_once_with(
        db,
        workspace_id="ws_1",
        actor=actor,
        action="conversation.deleted",
        detail={
            "conversation_id": "cnv_123",
            "assistant_id": "ast_1",
            "cancelled_turns": 1,
        },
    )
    db.commit.assert_awaited_once()


@pytest.mark.asyncio
async def test_remove_conversation_blocks_non_owner_or_missing():
    db = AsyncMock()
    actor = _actor("usr_other")

    with (
        patch.object(
            service,
            "owned",
            AsyncMock(
                side_effect=EntityNotFound("Không tìm thấy hội thoại.", code="conversation_not_found")
            ),
        ),
        pytest.raises(EntityNotFound) as exc_info,
    ):
        await service.remove(db, actor, "ws_1", "cnv_123")

    assert exc_info.value.code == "conversation_not_found"
    db.execute.assert_not_awaited()
    db.delete.assert_not_awaited()
    db.commit.assert_not_awaited()


@pytest.mark.asyncio
async def test_router_delete_conversation_returns_204():
    db = AsyncMock()
    actor = _actor()

    with patch.object(service, "remove", AsyncMock()) as mock_remove:
        response = await router.delete_conversation("ws_1", "cnv_123", db, actor)

    mock_remove.assert_awaited_once_with(db, actor, "ws_1", "cnv_123")
    assert response.status_code == 204
