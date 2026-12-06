"""Exchange sessions for Yahoo daily-collection completeness checks."""
from datetime import date, timedelta
from functools import lru_cache

import exchange_calendars as xcals


# These MICs use the same official equity session calendar as the mapped market.
# XATH is named ASEX in exchange_calendars.
MIC_CALENDAR_OVERRIDES = {
    "ARCX": "XNYS",
    "BATS": "XNYS",
    "XATH": "ASEX",
    "XNAS": "XNYS",
}


class UnsupportedMarketCalendar(ValueError):
    pass


@lru_cache(maxsize=32)
def calendar_for_mic(mic: str):
    normalized = mic.strip().upper()
    calendar_name = MIC_CALENDAR_OVERRIDES.get(normalized, normalized)
    try:
        return xcals.get_calendar(calendar_name)
    except xcals.errors.InvalidCalendarName as exc:
        raise UnsupportedMarketCalendar(
            f"no exchange calendar configured for MIC {normalized}"
        ) from exc


def expected_sessions(mic: str, start: date, end: date) -> tuple[date, ...]:
    """Return exchange sessions in [start, end); end is exclusive."""
    if end <= start:
        raise ValueError("end must be after start")
    sessions = calendar_for_mic(mic).sessions_in_range(start, end - timedelta(days=1))
    return tuple(session.date() for session in sessions)
