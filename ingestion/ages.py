"""Age buckets shared by the measurement tools.

The age of a row is the number of days between a reference day (for example the publication
day) and the date of its created_date. created_date is a floating timestamp (New York local
time, no zone); only its date part is used.

The buckets match the SoQL conditions in measure_updates.age_bucket_conditions(): the first
bucket has no lower limit, so a created_date after the reference day (a negative age) falls
into 0d, and the last bucket has no upper limit.
"""

from datetime import date

# (label, minimum age in days, maximum age in days or None for no limit)
AGE_BUCKETS: tuple[tuple[str, int, int | None], ...] = (
    ("0d", 0, 0),
    ("1d", 1, 1),
    ("2d", 2, 2),
    ("3-7d", 3, 7),
    ("8-30d", 8, 30),
    ("31-60d", 31, 60),
    ("61-365d", 61, 365),
    (">365d", 366, None),
)

AGE_LABELS: tuple[str, ...] = tuple(label for label, _, _ in AGE_BUCKETS)


def age_bucket(age_days: int) -> str:
    """The label of the bucket for an age in days; a negative age falls into the first bucket."""
    for label, min_age, max_age in AGE_BUCKETS:
        above_minimum = min_age == 0 or age_days >= min_age
        below_maximum = max_age is None or age_days <= max_age
        if above_minimum and below_maximum:
            return label
    raise AssertionError(f"no bucket for age {age_days}")  # unreachable: the buckets are complete


def age_days(reference: date, created_date: str) -> int:
    """Days from the date of created_date (for example 2026-11-30T23:59:55.000) to reference."""
    return (reference - date.fromisoformat(created_date[:10])).days
