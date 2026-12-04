"""Tests for the shared age buckets, and their agreement with the SoQL conditions."""

import re
from datetime import date, timedelta

import pytest

from ingestion.ages import AGE_LABELS, age_bucket, age_days
from ingestion.measure_updates import age_bucket_conditions

CONDITION_PART = re.compile(r"created_date (>=|<) '(\d{4}-\d{2}-\d{2})T00:00:00'")


def matches(condition: str, created: date) -> bool:
    """Evaluate a SoQL bucket condition from age_bucket_conditions() for a created date."""
    parts = CONDITION_PART.findall(condition)
    assert parts and " AND ".join(f"created_date {op} '{d}T00:00:00'" for op, d in parts) == (
        condition
    )
    return all(
        created >= date.fromisoformat(d) if op == ">=" else created < date.fromisoformat(d)
        for op, d in parts
    )


@pytest.mark.parametrize("day", [date(2026, 12, 2), date(2028, 3, 1), date(2027, 1, 1)])
def test_age_bucket_agrees_with_soql_conditions_at_every_day(day: date) -> None:
    conditions = age_bucket_conditions(day)
    assert [label for label, _ in conditions] == list(AGE_LABELS)
    # From two days in the future (negative age) to well past the last boundary.
    for offset in range(-2, 400):
        created = day - timedelta(days=offset)
        soql_labels = [label for label, condition in conditions if matches(condition, created)]
        assert soql_labels == [age_bucket(offset)], (day, created)


@pytest.mark.parametrize(
    ("age", "label"),
    [
        (-3, "0d"),
        (0, "0d"),
        (1, "1d"),
        (2, "2d"),
        (3, "3-7d"),
        (7, "3-7d"),
        (8, "8-30d"),
        (30, "8-30d"),
        (31, "31-60d"),
        (60, "31-60d"),
        (61, "61-365d"),
        (365, "61-365d"),
        (366, ">365d"),
        (5000, ">365d"),
    ],
)
def test_age_bucket_boundaries(age: int, label: str) -> None:
    assert age_bucket(age) == label


def test_age_days_uses_the_date_of_created_date() -> None:
    assert age_days(date(2026, 12, 3), "2026-11-30T23:59:55.000") == 3
    assert age_days(date(2026, 12, 3), "2026-12-03T00:00:01.000") == 0
    assert age_days(date(2026, 12, 3), "2026-12-04T08:00:00.000") == -1  # a future created_date
    # 2028 is a leap year: 2027-03-01 is 366 days before 2028-03-01.
    assert age_days(date(2028, 3, 1), "2027-03-01T12:00:00.000") == 366
    assert age_bucket(age_days(date(2028, 3, 1), "2027-03-02T12:00:00.000")) == "61-365d"
