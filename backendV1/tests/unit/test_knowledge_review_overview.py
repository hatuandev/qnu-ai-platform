from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

from qnu.domains.knowledge.sources.review_overview import spelling_status

NOW = datetime(2026, 11, 29, tzinfo=UTC)


def check(pass_number=1, **changes):
    fields = {
        "pass_number": pass_number,
        "total_passes": 2,
        "status": "completed",
        "expires_at": NOW + timedelta(minutes=1),
        "scope": "full",
        "checked": 5,
        "total": 5,
        "suggestions": 0,
        "ignored": 0,
        "reviewed": False,
    }
    return SimpleNamespace(**(fields | changes))


def test_a_complete_final_pass_does_not_hide_earlier_missing_coverage():
    first = check(checked=4, suggestions=2, ignored=1)
    assert spelling_status([first, check(2)], NOW) == ("partial", 1)
    assert spelling_status([check()], NOW) == ("partial", 0)


def test_merged_multi_pass_does_not_double_count_or_linger_after_approval():
    # Pass 2 already aggregates Pass 1 suggestions, so overview uses Pass 2 (100), not sum (180).
    pass1 = check(1, suggestions=80)
    pass2 = check(2, suggestions=100)
    assert spelling_status([pass1, pass2], NOW) == ("pending", 100)
    pass2_reviewed = check(2, suggestions=100, reviewed=True)
    assert spelling_status([pass1, pass2_reviewed], NOW) == ("complete", 0)


def test_completed_final_pass_uses_latest_verified_count_and_dispositions():
    # Pass 1 had 23 (21 + 2 withheld), Pass 2 cleared 1 via visual verification -> 22 shown in /review.
    pass1 = check(1, suggestions=23)
    pass2 = check(2, suggestions=22)
    assert spelling_status([pass1, pass2], NOW) == ("pending", 22)

    # Dispositions saved on Pass 2 must reduce the overview count instead of falling back to Pass 1.
    pass2_ignored = check(2, suggestions=22, ignored=10)
    assert spelling_status([pass1, pass2_ignored], NOW) == ("pending", 12)

    # If visual verification cleared all withheld suggestions, Pass 2 has 0 pending -> complete.
    pass1_false = check(1, suggestions=2)
    pass2_clean = check(2, suggestions=0)
    assert spelling_status([pass1_false, pass2_clean], NOW) == ("complete", 0)


def test_keeps_policy_skip_and_remaining_suggestions_distinct():
    assert spelling_status([check(scope="skipped")], NOW) == ("skipped", 0)
    assert spelling_status([check(), check(2, suggestions=2, ignored=1)], NOW) == ("pending", 1)
    assert spelling_status([check(), check(2, suggestions=2, reviewed=True)], NOW) == (
        "complete",
        0,
    )


def test_running_and_expired_checks_are_never_ready():
    assert spelling_status([check(status="running")], NOW) == ("running", 0)
    assert spelling_status([check(status="running", expires_at=NOW)], NOW) == ("failed", 0)


def test_reviewed_latest_pass_is_complete_when_version_bump_hides_earlier_pass():
    # After approval bumps TextVersion from 0 to 1, list_review_overviews only matches the
    # reviewed Pass 2 row (reviewed_version == 1), excluding unreviewed Pass 1 (version == 0).
    pass2_reviewed = check(2, total_passes=2, checked=1391, total=1391, suggestions=91, reviewed=True)
    assert spelling_status([pass2_reviewed], NOW) == ("complete", 0)

    # Even if Pass 1 had missing coverage earlier, an approved full Pass 2 stays complete.
    pass1_partial = check(1, total_passes=2, checked=1390, total=1391)
    assert spelling_status([pass1_partial, pass2_reviewed], NOW) == ("complete", 0)

    pass2_selected_reviewed = check(2, total_passes=2, scope="selected", checked=10, total=10, reviewed=True)
    assert spelling_status([pass2_selected_reviewed], NOW) == ("selected", 0)
