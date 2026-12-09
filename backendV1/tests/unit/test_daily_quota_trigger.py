from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

from qnu.domains.modelops.resilience.quota import (
    clear_key_quota_exhaustion,
    cycle_window,
    evaluate_key_quota,
    read_cycle_usage,
    record_cycle_usage,
)
from qnu.domains.modelops.resilience.schemas import ResiliencePolicy
from qnu.domains.modelops.resilience.service import POLICY_KEY, effective_policy, identity
from qnu.ports.provider_execution import ProviderFailure


def _make_owner(pid: str = "prv_owner", extra: dict | None = None):
    return SimpleNamespace(
        id=pid,
        base_url="https://api.cloudflare.com/client/v4/accounts/acc/ai/v1",
        model_name="",
        provider_type="openai_compatible",
        is_connection=True,
        extra_config=extra or {},
    )


def test_cycle_windows_utc_vn_pt():
    now = datetime(2026, 12, 7, 5, 30, 0, tzinfo=UTC)  # 12:30 VN
    assert cycle_window("none", now) is None

    utc_start, utc_next = cycle_window("daily_utc_00", now)
    assert utc_start == datetime(2026, 12, 7, 0, 0, 0, tzinfo=UTC)
    assert utc_next == datetime(2026, 12, 8, 0, 0, 0, tzinfo=UTC)

    vn_start, vn_next = cycle_window("daily_vn_00", now)
    assert vn_start == datetime(2026, 12, 6, 17, 0, 0, tzinfo=UTC)
    assert vn_next == datetime(2026, 12, 7, 17, 0, 0, tzinfo=UTC)

    pt_start, pt_next = cycle_window("daily_pt_00", now)
    assert pt_next > now >= pt_start
    assert (pt_next - pt_start) in (timedelta(hours=23), timedelta(hours=24), timedelta(hours=25))


def test_proactive_token_limit_warning_exhausted_and_auto_rollover():
    owner = _make_owner()
    policy = ResiliencePolicy(
        key_pool_enabled=True,
        max_key_attempts=15,
        daily_reset_schedule="daily_utc_00",
        daily_token_limit=100_000,
        warning_threshold_percent=80,
    )
    now = datetime(2026, 12, 7, 10, 0, 0, tzinfo=UTC)
    _, expected_reset = cycle_window("daily_utc_00", now)

    # 85% -> warning, not paused yet
    cooldown, reason = record_cycle_usage(
        owner,
        "key_1",
        policy,
        tokens=85_000,
        success=True,
        failure=None,
        code="ok",
        consecutive_failures=0,
        now=now,
    )
    assert cooldown is None
    assert reason is None
    _, _, entries = read_cycle_usage(owner, "daily_utc_00", now)
    q = evaluate_key_quota(entries["key_1"], policy, cooldown_until=None, now=now)
    assert q["quota_percent"] == 85
    assert q["quota_state"] == "warning"

    # +20k -> 105k >= 100k -> Trigger 1 pauses until next reset
    cooldown2, reason2 = record_cycle_usage(
        owner,
        "key_1",
        policy,
        tokens=20_000,
        success=True,
        failure=None,
        code="ok",
        consecutive_failures=0,
        now=now,
    )
    assert cooldown2 == expected_reset
    assert reason2 == "daily_token_limit_reached"
    _, _, entries2 = read_cycle_usage(owner, "daily_utc_00", now)
    q2 = evaluate_key_quota(entries2["key_1"], policy, cooldown_until=cooldown2, now=now)
    assert q2["quota_percent"] == 100
    assert q2["quota_state"] == "exhausted"

    # Next cycle after reset -> counters automatically roll over to 0
    after_reset = expected_reset + timedelta(minutes=1)
    _, _, entries_next = read_cycle_usage(owner, "daily_utc_00", after_reset)
    assert entries_next == {}
    q3 = evaluate_key_quota(None, policy, cooldown_until=cooldown2, now=after_reset)
    assert q3["quota_state"] == "ok"
    assert q3["cycle_tokens"] == 0


def test_reactive_429_daily_quota_trigger_and_manual_clear():
    owner = _make_owner()
    policy = ResiliencePolicy(
        key_pool_enabled=True,
        max_key_attempts=15,
        daily_reset_schedule="daily_utc_00",
        daily_exhausted_after_429s=3,
    )
    now = datetime(2026, 12, 7, 10, 0, 0, tzinfo=UTC)
    _, expected_reset = cycle_window("daily_utc_00", now)

    rpm_429 = ProviderFailure(upstream_status=429)
    # 1st and 2nd transient 429s do not trigger daily pause
    c1, _ = record_cycle_usage(
        owner, "key_a", policy, tokens=0, success=False, failure=rpm_429, code="rate_limited", consecutive_failures=1, now=now
    )
    c2, _ = record_cycle_usage(
        owner, "key_a", policy, tokens=0, success=False, failure=rpm_429, code="rate_limited", consecutive_failures=2, now=now
    )
    assert c1 is None and c2 is None

    # 3rd consecutive 429 triggers daily pause until reset
    c3, r3 = record_cycle_usage(
        owner, "key_a", policy, tokens=0, success=False, failure=rpm_429, code="rate_limited", consecutive_failures=3, now=now
    )
    assert c3 == expected_reset
    assert r3 == "repeated_429_daily_pause"

    # Explicit daily quota code pauses on the very 1st 429
    daily_429 = ProviderFailure(upstream_status=429)
    c_daily, r_daily = record_cycle_usage(
        owner, "key_b", policy, tokens=0, success=False, failure=daily_429, code="provider_daily_quota_exceeded", consecutive_failures=1, now=now
    )
    assert c_daily == expected_reset
    assert r_daily == "provider_daily_quota_429"

    # Manual clear unlocks key_a without affecting key_b
    clear_key_quota_exhaustion(owner, "key_a")
    _, _, entries = read_cycle_usage(owner, "daily_utc_00", now)
    assert entries["key_a"]["exhausted"] is False
    assert entries["key_b"]["exhausted"] is True


def test_effective_policy_inherits_daily_quota_from_shared_owner():
    owner = _make_owner("prv_root")
    owner_policy = ResiliencePolicy(
        key_pool_enabled=True,
        max_key_attempts=15,
        daily_reset_schedule="daily_utc_00",
        daily_token_limit=500_000,
        warning_threshold_percent=85,
        daily_exhausted_after_429s=3,
    )
    owner.extra_config = {
        POLICY_KEY: {
            "identity": identity(owner),
            "policy": owner_policy.model_dump(mode="json"),
        }
    }

    linked = _make_owner("prv_embed")
    linked_policy = ResiliencePolicy(key_pool_enabled=True, max_key_attempts=15)
    linked.extra_config = {
        POLICY_KEY: {
            "identity": identity(linked),
            "policy": linked_policy.model_dump(mode="json"),
        }
    }

    resolved = effective_policy(linked, owner)
    assert resolved.daily_reset_schedule == "daily_utc_00"
    assert resolved.daily_token_limit == 500_000
    assert resolved.warning_threshold_percent == 85
