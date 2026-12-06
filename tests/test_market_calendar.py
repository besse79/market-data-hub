from datetime import date

import pytest

from app.market_calendar import expected_sessions, UnsupportedMarketCalendar


def test_us_calendar_expected_sessions_excludes_weekends_and_exchange_holiday():
    assert expected_sessions("XNYS", date(2026, 11, 26), date(2026, 11, 30)) == (
        date(2026, 11, 27),
    )


def test_mic_calendar_mapping_covers_active_production_mics():
    mics = ("ARCX", "BATS", "XAMS", "XATH", "XBRU", "XDUB", "XETR",
            "XHEL", "XLIS", "XMAD", "XMIL", "XNAS", "XNYS", "XPAR", "XWBO")
    for mic in mics:
        assert expected_sessions(mic, date(2026, 11, 29), date(2026, 12, 6)) == (
            date(2026, 11, 30), date(2026, 12, 1), date(2026, 12, 2),
            date(2026, 12, 3), date(2026, 12, 4),
        )


def test_unknown_mic_fails_closed():
    with pytest.raises(UnsupportedMarketCalendar, match="no exchange calendar configured"):
        expected_sessions("ZZZZ", date(2026, 11, 29), date(2026, 12, 6))


def test_weekend_only_range_has_no_expected_sessions():
    assert expected_sessions("XNYS", date(2026, 11, 28), date(2026, 11, 30)) == ()
