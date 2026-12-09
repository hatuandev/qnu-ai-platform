"""Unit tests for smart key-pool rotation, health-first tie-breaking, and cooldown backoff."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from qnu.domains.modelops.models import ProviderKey
from qnu.domains.modelops.resilience.key_pool import (
    compute_cooldown_seconds,
    key_selection_order,
)


def _rank_key(k: SimpleNamespace) -> tuple:
    """Mirror key_selection_order(key_pool_enabled=True) in pure Python."""
    return (k.priority, k.consecutive_failures, k.updated_at, k.id)


def test_key_selection_order_clauses():
    pool_order = key_selection_order(True)
    assert pool_order == (
        ProviderKey.priority,
        ProviderKey.consecutive_failures,
        ProviderKey.updated_at,
        ProviderKey.id,
    )
    pinned_order = key_selection_order(False)
    assert pinned_order == (
        ProviderKey.priority,
        ProviderKey.created_at,
        ProviderKey.id,
    )


def test_equal_priority_rotates_round_robin_and_prefers_healthy_keys():
    t0 = datetime(2026, 11, 26, 10, 0, 0, tzinfo=UTC)
    keys = [
        SimpleNamespace(id="k1", priority=1, consecutive_failures=0, updated_at=t0),
        SimpleNamespace(
            id="k2", priority=1, consecutive_failures=0, updated_at=t0 + timedelta(seconds=1)
        ),
        SimpleNamespace(
            id="k3", priority=1, consecutive_failures=0, updated_at=t0 + timedelta(seconds=2)
        ),
        SimpleNamespace(id="k_backup", priority=2, consecutive_failures=0, updated_at=t0),
    ]

    picked = []
    for step in range(4):
        chosen = min(keys, key=_rank_key)
        picked.append(chosen.id)
        chosen.updated_at = t0 + timedelta(seconds=10 + step)

    # All priority=1 keys rotate strictly round-robin; priority=2 backup stays untouched.
    assert picked == ["k1", "k2", "k3", "k1"]

    # If k2 degrades (1 failure after cooldown expires), healthy k3 & k1 are preferred before k2.
    keys[1].consecutive_failures = 1
    keys[1].updated_at = t0  # Even with oldest timestamp, degraded key yields to healthy peers.
    next_two = []
    for step in range(2):
        chosen = min(keys, key=_rank_key)
        next_two.append(chosen.id)
        chosen.updated_at = t0 + timedelta(seconds=20 + step)
    assert next_two == ["k3", "k1"]

    # Once k2 succeeds and resets consecutive_failures = 0, it immediately rejoins top rotation.
    keys[1].consecutive_failures = 0
    assert min(keys, key=_rank_key).id == "k2"


def test_compute_cooldown_seconds_exponential_backoff_and_caps():
    assert compute_cooldown_seconds(30, 1) == 30
    assert compute_cooldown_seconds(30, 2) == 60
    assert compute_cooldown_seconds(30, 3) == 120
    assert compute_cooldown_seconds(30, 4) == 240
    assert compute_cooldown_seconds(30, 5) == 240  # capped at 8x
    assert compute_cooldown_seconds(30, 1, retry_after_seconds=900) == 900
    assert compute_cooldown_seconds(30, 1, retry_after_seconds=999999) == 86400
    assert compute_cooldown_seconds(30000, 4) == 86400


def test_child_model_inherits_parent_resilience_policy_unless_overridden():
    from qnu.domains.modelops.resilience.schemas import ResiliencePolicy
    from qnu.domains.modelops.resilience.service import POLICY_KEY, effective_policy, identity

    parent = SimpleNamespace(
        id="prv_parent",
        base_url="https://generativelanguage.googleapis.com/v1beta",
        model_name="",
        provider_type="google_gemini",
        extra_config={},
    )
    parent_policy = ResiliencePolicy(
        key_pool_enabled=True,
        max_key_attempts=3,
        rate_cooldown_seconds=90,
        auth_cooldown_seconds=600,
    )
    parent.extra_config = {
        POLICY_KEY: {
            "identity": identity(parent),
            "policy": parent_policy.model_dump(mode="json"),
        }
    }

    child_default = SimpleNamespace(
        id="prv_child_1",
        base_url="https://generativelanguage.googleapis.com/v1beta",
        model_name="gemini-3-flash-preview",
        provider_type="google_gemini",
        extra_config={},
    )
    inherited = effective_policy(child_default, parent)
    assert inherited.key_pool_enabled is True
    assert inherited.max_key_attempts == 3
    assert inherited.rate_cooldown_seconds == 90
    assert inherited.auth_cooldown_seconds == 600

    # Explicit configured policy on child overrides parent connection policy.
    child_override = SimpleNamespace(
        id="prv_child_2",
        base_url="https://generativelanguage.googleapis.com/v1beta",
        model_name="gemini-3-flash-preview",
        provider_type="google_gemini",
        extra_config={},
    )
    child_override.extra_config = {
        POLICY_KEY: {
            "identity": identity(child_override),
            "policy": ResiliencePolicy(key_pool_enabled=False, max_key_attempts=1).model_dump(
                mode="json"
            ),
        }
    }
    overridden = effective_policy(child_override, parent)
    assert overridden.key_pool_enabled is False
    assert overridden.max_key_attempts == 1

    # Stale parent policy must not be inherited.
    stale_parent = SimpleNamespace(
        id="prv_stale",
        base_url="https://changed.example/v1",
        model_name="",
        provider_type="google_gemini",
        extra_config={
            POLICY_KEY: {
                "identity": "outdated-hash",
                "policy": parent_policy.model_dump(mode="json"),
            }
        },
    )
    assert effective_policy(child_default, stale_parent).key_pool_enabled is False


def test_provider_failure_retryable_key_includes_401_403_429():
    from qnu.ports.provider_execution import ProviderFailure

    assert ProviderFailure(401).retryable_key is True
    assert ProviderFailure(403).retryable_key is True
    assert ProviderFailure(429).retryable_key is True
    assert ProviderFailure(400).retryable_key is False
    assert ProviderFailure(500).retryable_key is False
    assert ProviderFailure(503).retryable_key is False


@pytest.mark.asyncio
async def test_finish_handles_deleted_key_without_crashing(monkeypatch):
    from unittest.mock import AsyncMock

    from qnu.domains.modelops.resilience import key_pool

    owner = SimpleNamespace(
        id="prv_owner",
        extra_config={key_pool.LEASES_KEY: {"key_gone": {"token": "tok_1"}}},
    )
    monkeypatch.setattr(key_pool, "credential_owner", AsyncMock(return_value=owner))

    db = SimpleNamespace(
        get=AsyncMock(return_value=None),
        add=lambda _obj: None,
        commit=AsyncMock(),
    )
    lease = key_pool.KeyLease(
        provider_id="prv_child",
        model_name="gemini-3.5-flash-lite",
        key_id="key_gone",
        token="tok_1",
        secret="secret",
        policy=key_pool.ResiliencePolicy(),
    )
    await key_pool.finish(
        db,
        lease,
        call_id="call_1",
        capability="chat",
        code="ok",
        success=True,
    )
    assert "key_gone" not in owner.extra_config[key_pool.LEASES_KEY]
    db.commit.assert_awaited_once()
