"""Time windows in which the client does not allow extraction or loading.

All functions are pure and take the instant to check as an argument, so tests can pass any time.
India (IST) has no daylight saving, so a fixed +05:30 offset is exact.
"""
from __future__ import annotations

from dataclasses import dataclass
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


CATCH_UP_START = time(4, 45)  # extraction resumes after the batch window (D0 CON-01, D2)


def in_catchup_grace(moment: datetime) -> bool:
    """04:30-04:45 IST: the batch window is over but catch-up extraction only starts at 04:45, so SAP's
    nightly jobs can finish their tail."""
    return time(4, 30) <= to_ist(moment).time() < CATCH_UP_START


DRAIN_RAMP_MINUTES = 15  # after FinSight maintenance, load at a reduced share for this long (D4 "Drain")
DRAIN_RAMP_SHARE = 0.5


def finsight_drain_share(moment: datetime) -> float:
    """Share of the normal load rate the loaders may use: 0.5 in the 15 minutes after the FinSight
    maintenance window (first Sunday 06:00-06:15 IST), otherwise 1.0."""
    ist = to_ist(moment)
    is_first_sunday = ist.weekday() == SUNDAY and _nth_weekday_of_month(ist) == 1
    ramp_end = (datetime.combine(ist.date(), time(6, 0)) + timedelta(minutes=DRAIN_RAMP_MINUTES)).time()
    if is_first_sunday and time(6, 0) <= ist.time() < ramp_end:
        return DRAIN_RAMP_SHARE
    return 1.0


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


@dataclass(frozen=True)
class Schedule:
    """When one SAP source is extracted (api/API_SAP_Source.yaml, `schedule` and `freshnessTier`).

    Tier 1 and 2 run every 30 minutes, each source at its own minute offset so they do not all hit SAP
    at once: GL at HH:00 and HH:30, AP at HH:03 and HH:33, and so on. Tier 3 runs once a day at
    `daily_at` IST (05:00), after the source in `after` has finished that day.
    """

    tier: int
    offset_minutes: int | None = None  # Tier 1/2: minute within each half hour (0-29)
    daily_at: time | None = None       # Tier 3: time of day in IST
    after: str | None = None           # Tier 3: name of the source that must run first that day

    def slot_start(self, now: datetime) -> datetime:
        """Start (IST) of the slot `now` falls in: the latest scheduled start at or before `now`."""
        ist = to_ist(now)
        midnight = ist.replace(hour=0, minute=0, second=0, microsecond=0)
        if self.daily_at is not None:
            start = datetime.combine(ist.date(), self.daily_at, tzinfo=IST)
            return start if ist >= start else start - timedelta(days=1)
        minutes = ist.hour * 60 + ist.minute
        return midnight + timedelta(minutes=(minutes - self.offset_minutes) // 30 * 30 + self.offset_minutes)

    def next_start(self, now: datetime) -> datetime:
        """Start (IST) of the next slot after the current one."""
        step = timedelta(days=1) if self.daily_at is not None else timedelta(minutes=30)
        return self.slot_start(now) + step

    def describe(self) -> str:
        if self.daily_at is not None:
            text = f"Tier {self.tier}, daily {self.daily_at:%H:%M} IST"
            return f"{text} after {self.after}" if self.after else text
        return f"Tier {self.tier}, HH:{self.offset_minutes:02d} and HH:{self.offset_minutes + 30:02d} IST"


def schedule_block_reason(now: datetime, last_run_at: datetime | None, schedule: Schedule) -> str | None:
    """"waiting_for_slot" when the source already ran in the current slot, otherwise None."""
    if last_run_at is not None and last_run_at >= schedule.slot_start(now):
        return "waiting_for_slot"
    return None


def extraction_block_reason(
    now: datetime, last_run_at: datetime | None, interval_minutes: float, schedule: Schedule | None = None
) -> str | None:
    """Return why the extractor must not call SAP now, or None if it may.

    With a `schedule`, a source also waits for its own slot (see Schedule). The reasons are also used as
    the `reason` label of the integration_domain_paused metric.
    """
    if in_sap_batch_window(now):
        return "batch_window"
    if in_catchup_grace(now):
        return "catchup_grace"
    if in_sap_maintenance(now):
        return "sap_maintenance"
    if schedule is not None:
        reason = schedule_block_reason(now, last_run_at, schedule)
        if reason:
            return reason
    if last_run_at is not None and now - last_run_at < timedelta(minutes=interval_minutes):
        return "odp_min_interval"
    return None
