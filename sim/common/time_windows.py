"""Time windows in which the client does not allow extraction or loading.

All functions are pure and take the instant to check as an argument, so tests can pass any time.
India (IST) has no daylight saving, so a fixed +05:30 offset is exact.
"""
from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone

IST = timezone(timedelta(hours=5, minutes=30), "IST")

SATURDAY = 5
SUNDAY = 6


def utcnow() -> datetime:
    """Current time as a timezone-aware UTC datetime."""
    return datetime.now(timezone.utc)


def today_ist(now: datetime | None = None) -> date:
    """Today's calendar date in India."""
    return (now or utcnow()).astimezone(IST).date()


def to_ist(moment: datetime) -> datetime:
    """Convert a timezone-aware datetime to IST. Raises ValueError for naive datetimes."""
    if moment.tzinfo is None:
        raise ValueError("timezone-aware datetime required")
    return moment.astimezone(IST)


def _nth_weekday_of_month(day: datetime) -> int:
    """1 for the first Monday/Tuesday/... of the month, 2 for the second, and so on."""
    return (day.day - 1) // 7 + 1


def in_sap_batch_window(moment: datetime) -> bool:
    """01:00-04:30 IST daily: SAP runs its nightly jobs, so no heavy extraction."""
    return time(1, 0) <= to_ist(moment).time() < time(4, 30)


def in_sap_maintenance(moment: datetime) -> bool:
    """2nd and 4th Saturday 22:00 IST to Sunday 06:00 IST."""
    ist = to_ist(moment)
    if ist.weekday() == SATURDAY and _nth_weekday_of_month(ist) in (2, 4) and ist.time() >= time(22, 0):
        return True
    if ist.weekday() == SUNDAY and ist.time() < time(6, 0):
        saturday = ist - timedelta(days=1)
        return _nth_weekday_of_month(saturday) in (2, 4)
    return False


def in_finsight_maintenance(moment: datetime) -> bool:
    """First Sunday of the month 02:00-06:00 IST."""
    ist = to_ist(moment)
    is_first_sunday = ist.weekday() == SUNDAY and _nth_weekday_of_month(ist) == 1
    return is_first_sunday and time(2, 0) <= ist.time() < time(6, 0)


def extraction_block_reason(
    now: datetime, last_run_at: datetime | None, interval_minutes: float
) -> str | None:
    """Return why the extractor must not call SAP now, or None if it may.

    The reasons are also used as the `reason` label of the integration_domain_paused metric.
    """
    if in_sap_batch_window(now):
        return "batch_window"
    if in_sap_maintenance(now):
        return "sap_maintenance"
    if last_run_at is not None and now - last_run_at < timedelta(minutes=interval_minutes):
        return "odp_min_interval"
    return None
