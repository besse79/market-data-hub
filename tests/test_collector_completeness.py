from datetime import date, timedelta
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest

from app import collector


def candle():
    return {"Open": 10, "High": 12, "Low": 9, "Close": 11, "Volume": 100}


def test_missing_exchange_sessions_are_failed_before_any_bar_import(monkeypatch):
    importer = Mock()
    monkeypatch.setattr(collector, "import_bar", importer)
    rows = [(date(2026, 12, 4), candle())]

    with pytest.raises(collector.IncompleteYahooHistory) as exc:
        collector.collect_one(
            object(), instrument_id=uuid4(), symbol="AES", mic="XNYS", currency="USD",
            start=date(2026, 11, 29), end=date(2026, 12, 6),
            fetch=lambda *args: rows,
        )

    assert exc.value.expected_sessions == (
        date(2026, 11, 30), date(2026, 12, 1), date(2026, 12, 2),
        date(2026, 12, 3), date(2026, 12, 4),
    )
    assert exc.value.received_sessions == (date(2026, 12, 4),)
    assert exc.value.missing_sessions == exc.value.expected_sessions[:-1]
    importer.assert_not_called()


def test_incomplete_latest_session_is_targeted_retryable():
    exc = collector.IncompleteYahooHistory(
        "TECH", "XNAS",
        (date(2026, 12, 1), date(2026, 12, 2), date(2026, 12, 3), date(2026, 12, 4)),
        (date(2026, 12, 1), date(2026, 12, 2)),
    )
    assert collector.retryable_error(exc, date(2026, 12, 6),
                                     mic="XNAS", start=date(2026, 11, 29))


def test_missing_only_older_sessions_is_not_retried():
    exc = collector.IncompleteYahooHistory(
        "AES", "XNYS",
        (date(2026, 11, 30), date(2026, 12, 1), date(2026, 12, 2),
         date(2026, 12, 3), date(2026, 12, 4)),
        (date(2026, 11, 30), date(2026, 12, 1), date(2026, 12, 3), date(2026, 12, 4)),
    )
    assert not collector.retryable_error(exc, date(2026, 12, 6),
                                         mic="XNYS", start=date(2026, 11, 29))


def test_no_sessions_skips_provider_and_import(monkeypatch):
    importer = Mock()
    fetch = Mock()
    monkeypatch.setattr(collector, "import_bar", importer)
    result = collector.collect_one(
        object(), instrument_id=uuid4(), symbol="WEEKEND", mic="XNYS", currency="USD",
        start=date(2026, 11, 28), end=date(2026, 11, 30), fetch=fetch,
    )
    assert result == {"created": 0, "revised": 0, "unchanged": 0}
    fetch.assert_not_called()
    importer.assert_not_called()


def test_provider_weekend_row_is_rejected(monkeypatch):
    importer = Mock()
    monkeypatch.setattr(collector, "import_bar", importer)
    rows = [
        (date(2026, 11, 29), candle()),
        (date(2026, 11, 30), candle()),
    ]
    with pytest.raises(ValueError, match="non-session dates"):
        collector.collect_one(
            object(), instrument_id=uuid4(), symbol="WEEKEND.ROW", mic="XNYS", currency="USD",
            start=date(2026, 11, 28), end=date(2026, 12, 1), fetch=lambda *args: rows,
        )
    importer.assert_not_called()
