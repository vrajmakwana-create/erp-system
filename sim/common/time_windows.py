"""Client time-window constraints (brief B8.3, DESIGN_BASELINE "Constraints"). Pure functions so
tests can pass any instant (TST-NFR-007). IST has no daylight saving, so a fixed +05:30 offset is exact."""
from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone

IST = timezone(timedelta(hours=5, minutes=30), "IST")


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def today_ist(now: datetime | None = None) -> date:
    """Today's calendar date in India."""
    return (now or utcnow()).astimezone(IST).date()


def to_ist(t: datetime) -> datetime:
    if t.tzinfo is None:
        raise ValueError("timezone-aware datetime required")
    return t.astimezone(IST)


def _nth_weekday(d: datetime) -> int:
    return (d.day - 1) // 7 + 1


def in_sap_batch_window(t: datetime) -> bool:
    """01:00-04:30 IST daily: nightly job RGGBS000, no heavy extraction."""
    return time(1, 0) <= to_ist(t).time() < time(4, 30)


def in_sap_maintenance(t: datetime) -> bool:
    """2nd and 4th Saturday 22:00 IST to Sunday 06:00 IST."""
    ist = to_ist(t)
    if ist.weekday() == 5 and _nth_weekday(ist) in (2, 4) and ist.time() >= time(22, 0):
        return True
    if ist.weekday() == 6 and ist.time() < time(6, 0):
        saturday = ist - timedelta(days=1)
        return _nth_weekday(saturday) in (2, 4)
    return False


def in_finsight_maintenance(t: datetime) -> bool:
    """First Sunday of the month 02:00-06:00 IST."""
    ist = to_ist(t)
    return ist.weekday() == 6 and _nth_weekday(ist) == 1 and time(2, 0) <= ist.time() < time(6, 0)


def extraction_block_reason(
    now: datetime, last_run_at: datetime | None, interval_minutes: float
) -> str | None:
    """Reason the extractor must not call SAP now, or None. Reasons match the
    `integration_domain_paused{reason}` label values of D6 where one exists."""
    if in_sap_batch_window(now):
        return "batch_window"
    if in_sap_maintenance(now):
        return "sap_maintenance"
    if last_run_at is not None and now - last_run_at < timedelta(minutes=interval_minutes):
        return "odp_min_interval"
    return None
