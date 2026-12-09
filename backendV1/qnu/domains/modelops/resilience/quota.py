"""Daily quota cycle tracking and auto-reset triggers for shared/standalone key pools."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone, tzinfo
from typing import TYPE_CHECKING, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

if TYPE_CHECKING:
    from qnu.domains.modelops.models import Provider
    from qnu.domains.modelops.resilience.schemas import ResiliencePolicy
    from qnu.ports.provider_execution import ProviderFailure

DAILY_USAGE_KEY = "key_daily_usage_v1"
ResetSchedule = Literal["none", "daily_utc_00", "daily_pt_00", "daily_vn_00"]

_DAILY_QUOTA_HINTS = (
    "neurons",
    "daily",
    "per day",
    "per_day",
    "rpd",
    "insufficient_quota",
    "quota exceeded",
    "exceeded your current quota",
    "daily limit",
    "day limit",
)


def _tz_for(schedule: ResetSchedule) -> tzinfo | None:
    if schedule == "none":
        return None
    if schedule == "daily_utc_00":
        return UTC
    if schedule == "daily_vn_00":
        try:
            return ZoneInfo("Asia/Ho_Chi_Minh")
        except ZoneInfoNotFoundError:
            return timezone(timedelta(hours=7))
    if schedule == "daily_pt_00":
        try:
            return ZoneInfo("America/Los_Angeles")
        except ZoneInfoNotFoundError:
            return timezone(timedelta(hours=-8))
    return None


def cycle_window(
    schedule: ResetSchedule, now: datetime | None = None
) -> tuple[datetime, datetime] | None:
    """Return (cycle_start_utc, next_reset_utc) for the active daily quota cycle."""
    tz = _tz_for(schedule)
    if tz is None:
        return None
    current = (now or datetime.now(UTC)).astimezone(tz)
    local_start = current.replace(hour=0, minute=0, second=0, microsecond=0)
    next_local_date = (local_start + timedelta(days=1)).date()
    local_next = datetime(
        next_local_date.year,
        next_local_date.month,
        next_local_date.day,
        0,
        0,
        0,
        tzinfo=tz,
    )
    return local_start.astimezone(UTC), local_next.astimezone(UTC)


def is_daily_quota_error(code: str, failure: ProviderFailure | None) -> bool:
    haystack = f"{code} {getattr(failure, 'detail', '') or ''}".lower()
    return any(hint in haystack for hint in _DAILY_QUOTA_HINTS)


def is_rate_limit_failure(code: str, failure: ProviderFailure | None) -> bool:
    if failure is None:
        return False
    if failure.upstream_status == 429:
        return True
    low = code.lower()
    return "rate_limit" in low or "quota" in low


def read_cycle_usage(
    owner: Provider,
    schedule: ResetSchedule,
    now: datetime | None = None,
) -> tuple[datetime | None, datetime | None, dict[str, dict]]:
    window = cycle_window(schedule, now)
    if window is None:
        return None, None, {}
    cycle_start, next_reset = window
    stored = (owner.extra_config or {}).get(DAILY_USAGE_KEY)
    if not isinstance(stored, dict):
        return cycle_start, next_reset, {}
    if stored.get("cycle_start") != cycle_start.isoformat() or stored.get("schedule") != schedule:
        return cycle_start, next_reset, {}
    keys = stored.get("keys")
    return cycle_start, next_reset, (dict(keys) if isinstance(keys, dict) else {})


def record_cycle_usage(
    owner: Provider,
    key_id: str,
    policy: ResiliencePolicy,
    *,
    tokens: int | None,
    success: bool,
    failure: ProviderFailure | None,
    code: str,
    consecutive_failures: int,
    now: datetime | None = None,
) -> tuple[datetime | None, str | None]:
    """Update per-key cycle counters on owner.extra_config and evaluate auto-pause triggers."""
    schedule = policy.daily_reset_schedule
    window = cycle_window(schedule, now)
    if window is None:
        return None, None
    cycle_start, next_reset = window
    _, _, keys = read_cycle_usage(owner, schedule, now)
    current = dict(
        keys.get(key_id)
        or {"requests": 0, "tokens": 0, "exhausted": False, "reason": None}
    )
    current["requests"] = int(current.get("requests") or 0) + 1
    if isinstance(tokens, int) and tokens > 0:
        current["tokens"] = int(current.get("tokens") or 0) + tokens

    triggered_reason: str | None = None
    if success:
        if (
            policy.daily_token_limit is not None
            and current["tokens"] >= policy.daily_token_limit
        ):
            triggered_reason = "daily_token_limit_reached"
        elif (
            policy.daily_request_limit is not None
            and current["requests"] >= policy.daily_request_limit
        ):
            triggered_reason = "daily_request_limit_reached"
        else:
            current["exhausted"] = False
            current["reason"] = None
    elif failure is not None and failure.retryable_key and is_rate_limit_failure(code, failure):
        if is_daily_quota_error(code, failure):
            triggered_reason = "provider_daily_quota_429"
        elif consecutive_failures >= policy.daily_exhausted_after_429s:
            triggered_reason = "repeated_429_daily_pause"

    if triggered_reason is not None:
        current["exhausted"] = True
        current["reason"] = triggered_reason

    keys[key_id] = current
    owner.extra_config = {
        **(owner.extra_config or {}),
        DAILY_USAGE_KEY: {
            "schedule": schedule,
            "cycle_start": cycle_start.isoformat(),
            "next_reset_at": next_reset.isoformat(),
            "keys": keys,
        },
    }
    if triggered_reason is not None:
        return next_reset, triggered_reason
    return None, None


def clear_key_quota_exhaustion(owner: Provider, key_id: str | None = None) -> None:
    stored = (owner.extra_config or {}).get(DAILY_USAGE_KEY)
    if not isinstance(stored, dict):
        return
    raw_keys = stored.get("keys")
    if not isinstance(raw_keys, dict):
        return
    keys = {k: dict(v) if isinstance(v, dict) else v for k, v in raw_keys.items()}
    targets = [key_id] if key_id is not None else list(keys.keys())
    changed = False
    for kid in targets:
        entry = keys.get(kid)
        if isinstance(entry, dict) and (entry.get("exhausted") or entry.get("reason")):
            entry["exhausted"] = False
            entry["reason"] = None
            changed = True
    if changed:
        owner.extra_config = {
            **(owner.extra_config or {}),
            DAILY_USAGE_KEY: {**stored, "keys": keys},
        }


def evaluate_key_quota(
    entry: dict | None,
    policy: ResiliencePolicy,
    *,
    cooldown_until: datetime | None,
    now: datetime,
) -> dict:
    cycle_requests = int((entry or {}).get("requests") or 0)
    cycle_tokens = int((entry or {}).get("tokens") or 0)
    exhausted_flag = bool((entry or {}).get("exhausted"))
    reason = (entry or {}).get("reason") if exhausted_flag else None

    pcts: list[float] = []
    if policy.daily_token_limit and policy.daily_token_limit > 0:
        pcts.append((cycle_tokens / policy.daily_token_limit) * 100.0)
    if policy.daily_request_limit and policy.daily_request_limit > 0:
        pcts.append((cycle_requests / policy.daily_request_limit) * 100.0)

    quota_percent: int | None = None
    if pcts:
        quota_percent = min(100, round(max(pcts)))
    elif exhausted_flag and cooldown_until is not None and cooldown_until > now:
        quota_percent = 100

    in_cooldown = cooldown_until is not None and cooldown_until > now
    if exhausted_flag and in_cooldown:
        quota_state: Literal["ok", "warning", "exhausted"] = "exhausted"
    elif quota_percent is not None and quota_percent >= 100:
        quota_state = "exhausted"
    elif quota_percent is not None and quota_percent >= policy.warning_threshold_percent:
        quota_state = "warning"
    else:
        quota_state = "ok"

    return {
        "cycle_requests": cycle_requests,
        "cycle_tokens": cycle_tokens,
        "quota_percent": quota_percent,
        "quota_state": quota_state,
        "exhausted_reason": reason if quota_state == "exhausted" else None,
    }
